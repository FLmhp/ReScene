//! Desktop shell: hosts the shared workbench and caches scene artifacts locally.

use std::collections::HashMap;
use std::future::Future;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};

use futures_util::StreamExt;
use sha2::{Digest, Sha256};
use tauri::{
    LogicalPosition, LogicalRect, LogicalSize, Manager, PhysicalPosition, PhysicalSize,
    WebviewWindow, WindowEvent,
};
use tokio::io::{AsyncReadExt, AsyncWriteExt};

const CACHE_DIR: &str = "artifacts";
const HASH_BUFFER: usize = 64 * 1024;
static NEXT_PART: AtomicU64 = AtomicU64::new(0);
static CACHE_LOCKS: OnceLock<Mutex<HashMap<PathBuf, Arc<tokio::sync::Mutex<()>>>>> =
    OnceLock::new();

// The registry mutex is held only for lookup/removal, never across an await.
// Drop also removes cancelled waiters, so abandoned requests cannot leak keys.
struct CacheLock {
    target: PathBuf,
    entry: Arc<tokio::sync::Mutex<()>>,
}

impl CacheLock {
    fn new(target: &Path) -> Self {
        let mut locks = CACHE_LOCKS.get_or_init(Default::default).lock().unwrap();
        let entry = locks.entry(target.to_owned()).or_default().clone();
        Self {
            target: target.to_owned(),
            entry,
        }
    }
}

impl Drop for CacheLock {
    fn drop(&mut self) {
        let mut locks = CACHE_LOCKS.get_or_init(Default::default).lock().unwrap();
        if Arc::strong_count(&self.entry) == 2 {
            locks.remove(&self.target);
        }
    }
}

fn cache_path(
    app: &tauri::AppHandle,
    reconstruction_id: &str,
    extension: &str,
    sha256: &str,
    size: u64,
) -> Result<PathBuf, String> {
    let id_hash = format!("{:x}", Sha256::digest(reconstruction_id.as_bytes()));
    let directory = app
        .path()
        .app_cache_dir()
        .map_err(|error| error.to_string())?
        .join(CACHE_DIR);
    Ok(directory.join(format!("{id_hash}-{sha256}-{size}.{extension}")))
}

async fn verified(path: &Path, sha256: &str, size: u64) -> bool {
    let mut file = match tokio::fs::File::open(path).await {
        Ok(file) => file,
        Err(_) => return false,
    };
    if file.metadata().await.map(|metadata| metadata.len()).ok() != Some(size) {
        return false;
    }
    let mut hash = Sha256::new();
    let mut buffer = vec![0u8; HASH_BUFFER];
    loop {
        match file.read(&mut buffer).await {
            Ok(0) => break,
            Ok(count) => hash.update(&buffer[..count]),
            Err(_) => return false,
        }
    }
    format!("{:x}", hash.finalize()) == sha256
}

static HTTPS_CLIENT: OnceLock<reqwest::Client> = OnceLock::new();

fn https_client() -> Result<reqwest::Client, String> {
    if let Some(client) = HTTPS_CLIENT.get() {
        return Ok(client.clone());
    }
    let client = reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::custom(|attempt| {
            if attempt.url().scheme() != "https" || attempt.previous().len() >= 10 {
                attempt.error("unsafe or excessive artifact redirect")
            } else {
                attempt.follow()
            }
        }))
        .build()
        .map_err(|error| error.to_string())?;
    // Only a successfully built client is cached; a failure is retried next call.
    Ok(HTTPS_CLIENT.get_or_init(|| client).clone())
}

async fn stream_to_file(
    response: reqwest::Response,
    partial: &Path,
    sha256: &str,
    size: u64,
) -> Result<(), String> {
    let mut file = tokio::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(partial)
        .await
        .map_err(|error| error.to_string())?;
    let mut stream = response.bytes_stream();
    let mut hash = Sha256::new();
    let mut received = 0u64;
    while let Some(chunk) = stream.next().await {
        let bytes = chunk.map_err(|error| error.to_string())?;
        received = received
            .checked_add(bytes.len() as u64)
            .ok_or("artifact too large")?;
        if received > size {
            return Err("artifact size mismatch".into());
        }
        file.write_all(&bytes)
            .await
            .map_err(|error| error.to_string())?;
        hash.update(bytes);
    }
    if received != size || format!("{:x}", hash.finalize()) != sha256 {
        return Err("artifact checksum or size mismatch".into());
    }
    file.flush().await.map_err(|error| error.to_string())?;
    file.sync_all().await.map_err(|error| error.to_string())?;
    Ok(())
}

/// Return only a size- and SHA-256-verified artifact, published atomically.
#[tauri::command]
async fn cache_artifact(
    app: tauri::AppHandle,
    url: String,
    reconstruction_id: String,
    kind: String,
    sha256: String,
    size: u64,
) -> Result<String, String> {
    let sha256 = sha256.to_ascii_lowercase();
    let extension = match kind.to_ascii_lowercase().as_str() {
        "spz" => "spz",
        "ply" => "ply",
        _ => return Err("unsupported artifact kind".into()),
    };
    if reconstruction_id.is_empty()
        || sha256.len() != 64
        || !sha256.bytes().all(|byte| byte.is_ascii_hexdigit())
        || size == 0
    {
        return Err("invalid artifact identity".into());
    }
    let parsed = reqwest::Url::parse(&url).map_err(|error| error.to_string())?;
    if parsed.scheme() != "https" {
        return Err("only https artifacts can be cached".into());
    }
    let target = cache_path(&app, &reconstruction_id, extension, &sha256, size)?;
    let expected_hash = &sha256;
    cache_with_download(target, &sha256, size, |partial| async move {
        let response = https_client()?
            .get(parsed)
            .send()
            .await
            .map_err(|error| error.to_string())?;
        if !response.status().is_success() {
            return Err(format!("download failed with {}", response.status()));
        }
        stream_to_file(response, &partial, expected_hash, size).await
    })
    .await
}

async fn cache_with_download<F, Fut>(
    target: PathBuf,
    sha256: &str,
    size: u64,
    download: F,
) -> Result<String, String>
where
    F: FnOnce(PathBuf) -> Fut,
    Fut: Future<Output = Result<(), String>>,
{
    let lock = CacheLock::new(&target);
    let _guard = lock.entry.lock().await;
    if verified(&target, sha256, size).await {
        return Ok(target.to_string_lossy().into_owned());
    }
    let parent = target.parent().ok_or("invalid cache directory")?;
    tokio::fs::create_dir_all(parent)
        .await
        .map_err(|error| error.to_string())?;
    let partial = parent.join(format!(
        ".{}-{}-{}.part",
        std::process::id(),
        NEXT_PART.fetch_add(1, Ordering::Relaxed),
        sha256
    ));
    // A previous crash can leave a stale file with a reused process ID.
    if tokio::fs::metadata(&partial).await.is_ok() {
        tokio::fs::remove_file(&partial)
            .await
            .map_err(|error| error.to_string())?;
    }
    if let Err(error) = download(partial.clone()).await {
        let _ = tokio::fs::remove_file(&partial).await;
        return Err(error);
    }
    if verified(&target, sha256, size).await {
        let _ = tokio::fs::remove_file(&partial).await;
        return Ok(target.to_string_lossy().into_owned());
    }
    // Windows cannot replace an existing file. A competing successful download
    // is reusable; otherwise discard the corrupt entry before publication.
    if tokio::fs::metadata(&target).await.is_ok() {
        if let Err(error) = tokio::fs::remove_file(&target).await {
            let _ = tokio::fs::remove_file(&partial).await;
            return Err(error.to_string());
        }
    }
    match tokio::fs::rename(&partial, &target).await {
        Ok(()) => Ok(target.to_string_lossy().into_owned()),
        Err(error) => {
            let _ = tokio::fs::remove_file(&partial).await;
            if verified(&target, sha256, size).await {
                Ok(target.to_string_lossy().into_owned())
            } else {
                Err(error.to_string())
            }
        }
    }
}

const WINDOW_WIDTH: f64 = 1200.0;
const WINDOW_HEIGHT: f64 = 760.0;
const MIN_WINDOW_WIDTH: f64 = 640.0;
const MIN_WINDOW_HEIGHT: f64 = 480.0;

/// Snap a logical value to the physical pixel grid so a fractional scale
/// factor cannot leave the window straddling work-area edges.
fn snap_logical(value: f64, scale: f64) -> f64 {
    (value * scale).round() / scale
}

/// Clamp the desired size into the work area, then centre the window in it.
/// The minimum only applies while the work area itself is large enough;
/// a work area smaller than the minimum wins so the window stays visible.
fn fit_to_work_area(
    work_area: LogicalRect<f64, f64>,
    desired: LogicalSize<f64>,
    minimum: LogicalSize<f64>,
    scale: f64,
) -> (LogicalSize<f64>, LogicalPosition<f64>) {
    let scale = if scale.is_finite() && scale > 0.0 {
        scale
    } else {
        1.0
    };
    let area_width = work_area.size.width.max(0.0);
    let area_height = work_area.size.height.max(0.0);
    let min_width = minimum.width.min(area_width);
    let min_height = minimum.height.min(area_height);

    let width = snap_logical(desired.width.min(area_width).max(min_width), scale)
        .clamp(min_width, area_width);
    let height = snap_logical(desired.height.min(area_height).max(min_height), scale)
        .clamp(min_height, area_height);

    let free_width = (area_width - width).max(0.0);
    let free_height = (area_height - height).max(0.0);
    let x = snap_logical(work_area.position.x + free_width / 2.0, scale)
        .clamp(work_area.position.x, work_area.position.x + free_width);
    let y = snap_logical(work_area.position.y + free_height / 2.0, scale)
        .clamp(work_area.position.y, work_area.position.y + free_height);

    (LogicalSize::new(width, height), LogicalPosition::new(x, y))
}

fn try_fit_window(window: &WebviewWindow) -> tauri::Result<()> {
    let Some(monitor) = window.current_monitor()? else {
        return Ok(());
    };
    let monitor_scale = monitor.scale_factor();
    let scale = if monitor_scale.is_finite() && monitor_scale > 0.0 {
        monitor_scale
    } else {
        1.0
    };
    let area = monitor.work_area();
    let work_area = LogicalRect {
        position: LogicalPosition::new(
            f64::from(area.position.x) / scale,
            f64::from(area.position.y) / scale,
        ),
        size: LogicalSize::new(
            f64::from(area.size.width) / scale,
            f64::from(area.size.height) / scale,
        ),
    };
    let desired = LogicalSize::new(WINDOW_WIDTH, WINDOW_HEIGHT);
    let minimum = LogicalSize::new(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT);
    let (size, position) = fit_to_work_area(work_area, desired, minimum, scale);

    // Recompute the physical minimum for the current DPI: a PhysicalSize set
    // under one scale factor would become the wrong logical minimum under another.
    let min_width = (minimum.width.min(work_area.size.width) * scale)
        .round()
        .max(1.0) as u32;
    let min_height = (minimum.height.min(work_area.size.height) * scale)
        .round()
        .max(1.0) as u32;
    window.set_min_size(Some(PhysicalSize::new(min_width, min_height)))?;
    window.set_size(PhysicalSize::new(
        (size.width * scale).round().max(1.0) as u32,
        (size.height * scale).round().max(1.0) as u32,
    ))?;
    window.set_position(PhysicalPosition::new(
        (position.x * scale).round() as i32,
        (position.y * scale).round() as i32,
    ))?;
    Ok(())
}

fn fit_window(window: &WebviewWindow) {
    if let Err(error) = try_fit_window(window) {
        eprintln!("failed to fit the ReScene window to the monitor work area: {error}");
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .setup(|app| {
            if let Some(window) = app.get_webview_window("main") {
                fit_window(&window);
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::ScaleFactorChanged { .. } = event {
                if let Some(webview) = window.app_handle().get_webview_window(window.label()) {
                    fit_window(&webview);
                }
            }
        })
        .invoke_handler(tauri::generate_handler![cache_artifact])
        .run(tauri::generate_context!())
        .expect("failed to start the ReScene desktop shell");
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::AtomicUsize;
    use tokio::sync::oneshot;

    fn fixture() -> (PathBuf, String) {
        let dir = std::env::temp_dir().join(format!(
            "rescene-cache-test-{}-{}",
            std::process::id(),
            NEXT_PART.fetch_add(1, Ordering::Relaxed)
        ));
        (dir, format!("{:x}", Sha256::digest(b"complete")))
    }

    #[test]
    fn same_key_reuses_published_file_and_retries_failure() {
        tauri::async_runtime::block_on(async {
            let (dir, hash) = fixture();
            let target = dir.join("scene.spz");
            let calls = AtomicUsize::new(0);
            let (started_tx, started_rx) = oneshot::channel();
            let (release_tx, release_rx) = oneshot::channel();
            let first = cache_with_download(target.clone(), &hash, 8, |partial| async {
                calls.fetch_add(1, Ordering::SeqCst);
                started_tx.send(()).unwrap();
                release_rx.await.unwrap();
                tokio::fs::write(partial, b"complete")
                    .await
                    .map_err(|e| e.to_string())
            });
            let second = async {
                started_rx.await.unwrap();
                let request = cache_with_download(target.clone(), &hash, 8, |partial| async {
                    calls.fetch_add(1, Ordering::SeqCst);
                    tokio::fs::write(partial, b"complete")
                        .await
                        .map_err(|e| e.to_string())
                });
                let release = async {
                    release_tx.send(()).unwrap();
                };
                let (result, ()) = futures_util::join!(request, release);
                result
            };
            let (a, b) = futures_util::join!(first, second);
            assert_eq!(a.unwrap(), b.unwrap());
            assert_eq!(calls.load(Ordering::SeqCst), 1);
            assert_eq!(tokio::fs::read(&target).await.unwrap(), b"complete");
            let open_file = tokio::fs::File::open(&target).await.unwrap();
            let cached = cache_with_download(target.clone(), &hash, 8, |_| async {
                Err("cached artifact should not be downloaded".into())
            })
            .await;
            assert!(cached.is_ok());
            drop(open_file);
            // A corrupt historical entry is replaced; an interrupted download is cleaned up.
            tokio::fs::write(&target, b"broken").await.unwrap();
            let failed = cache_with_download(target.clone(), &hash, 8, |partial| async move {
                tokio::fs::write(partial, b"partial").await.unwrap();
                Err("network failure".into())
            })
            .await;
            assert!(failed.is_err());
            let mut entries = tokio::fs::read_dir(&dir).await.unwrap();
            assert_eq!(entries.next_entry().await.unwrap().unwrap().path(), target);
            assert!(entries.next_entry().await.unwrap().is_none());
            let retry = cache_with_download(target.clone(), &hash, 8, |partial| async move {
                tokio::fs::write(partial, b"complete")
                    .await
                    .map_err(|e| e.to_string())
            })
            .await;
            assert!(retry.is_ok());
            assert_eq!(tokio::fs::read(&target).await.unwrap(), b"complete");
            tokio::fs::remove_dir_all(dir).await.unwrap();
        });
    }

    #[test]
    fn waiting_request_retries_failed_download() {
        tauri::async_runtime::block_on(async {
            let (dir, hash) = fixture();
            let target = dir.join("scene");
            let (started_tx, started_rx) = oneshot::channel();
            let (release_tx, release_rx) = oneshot::channel();
            let first = cache_with_download(target.clone(), &hash, 8, |partial| async move {
                tokio::fs::write(partial, b"partial").await.unwrap();
                started_tx.send(()).unwrap();
                release_rx.await.unwrap();
                Err("network failure".into())
            });
            let second = async {
                started_rx.await.unwrap();
                let retry = cache_with_download(target.clone(), &hash, 8, |partial| async move {
                    tokio::fs::write(partial, b"complete")
                        .await
                        .map_err(|e| e.to_string())
                });
                let release = async {
                    release_tx.send(()).unwrap();
                };
                futures_util::join!(retry, release).0
            };
            let (failed, succeeded) = futures_util::join!(first, second);
            assert!(failed.is_err());
            assert!(succeeded.is_ok());
            assert_eq!(tokio::fs::read(&target).await.unwrap(), b"complete");
            let mut entries = tokio::fs::read_dir(&dir).await.unwrap();
            assert!(entries.next_entry().await.unwrap().is_some());
            assert!(entries.next_entry().await.unwrap().is_none());
            tokio::fs::remove_dir_all(dir).await.unwrap();
        });
    }

    #[test]
    fn distinct_keys_download_concurrently() {
        tauri::async_runtime::block_on(async {
            let (dir, hash) = fixture();
            let (started_tx, started_rx) = oneshot::channel();
            let (release_tx, release_rx) = oneshot::channel();
            let first = cache_with_download(dir.join("first"), &hash, 8, |partial| async move {
                started_tx.send(()).unwrap();
                release_rx.await.unwrap();
                tokio::fs::write(partial, b"complete")
                    .await
                    .map_err(|e| e.to_string())
            });
            let second = async {
                started_rx.await.unwrap();
                cache_with_download(dir.join("second"), &hash, 8, |partial| async move {
                    release_tx.send(()).unwrap();
                    tokio::fs::write(partial, b"complete")
                        .await
                        .map_err(|e| e.to_string())
                })
                .await
            };
            let (a, b) = futures_util::join!(first, second);
            assert!(a.is_ok() && b.is_ok());
            tokio::fs::remove_dir_all(dir).await.unwrap();
        });
    }

    fn work_area(x: f64, y: f64, width: f64, height: f64) -> LogicalRect<f64, f64> {
        LogicalRect {
            position: LogicalPosition::new(x, y),
            size: LogicalSize::new(width, height),
        }
    }

    fn fit(area: LogicalRect<f64, f64>, scale: f64) -> (LogicalSize<f64>, LogicalPosition<f64>) {
        fit_to_work_area(
            area,
            LogicalSize::new(WINDOW_WIDTH, WINDOW_HEIGHT),
            LogicalSize::new(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT),
            scale,
        )
    }

    fn assert_close(actual: f64, expected: f64) {
        assert!(
            (actual - expected).abs() < 1e-9,
            "expected {expected}, got {actual}"
        );
    }

    #[test]
    fn window_fits_1920x1080_at_scale_1() {
        let (size, position) = fit(work_area(0.0, 0.0, 1920.0, 1080.0), 1.0);
        assert_close(size.width, 1200.0);
        assert_close(size.height, 760.0);
        assert_close(position.x, 360.0);
        assert_close(position.y, 160.0);
    }

    #[test]
    fn window_fits_2560x1440_at_scale_1_5() {
        let (size, position) = fit(work_area(0.0, 0.0, 2560.0, 1440.0), 1.5);
        assert_close(size.width, 1200.0);
        assert_close(size.height, 760.0);
        assert_close(position.x, 680.0);
        assert_close(position.y, 340.0);
        assert_close(position.x * 1.5, (position.x * 1.5).round());
        assert_close(position.y * 1.5, (position.y * 1.5).round());
    }

    #[test]
    fn window_fits_3840x2160_at_scale_2() {
        let (size, position) = fit(work_area(0.0, 0.0, 3840.0, 2160.0), 2.0);
        assert_close(size.width, 1200.0);
        assert_close(size.height, 760.0);
        assert_close(position.x, 1320.0);
        assert_close(position.y, 700.0);
    }

    #[test]
    fn window_shrinks_to_work_area_smaller_than_minimum() {
        let (size, position) = fit(work_area(0.0, 0.0, 320.0, 240.0), 1.0);
        assert_close(size.width, 320.0);
        assert_close(size.height, 240.0);
        assert_close(position.x, 0.0);
        assert_close(position.y, 0.0);
    }

    #[test]
    fn window_centres_on_negative_origin_monitor() {
        let (size, position) = fit(work_area(-2560.0, 0.0, 2560.0, 1440.0), 1.0);
        assert_close(size.width, 1200.0);
        assert_close(size.height, 760.0);
        assert_close(position.x, -1880.0);
        assert_close(position.y, 340.0);
    }

    #[test]
    fn window_stays_on_screen_at_fractional_scale() {
        let (size, position) = fit(work_area(-1536.0, -10.0, 1536.0, 864.0), 1.25);
        assert_close(size.width, 1200.0);
        assert_close(size.height, 760.0);
        assert_close(position.x, -1368.0);
        // Snapped to the physical grid, then kept inside the fractional work area.
        assert_close(position.y * 1.25, 53.0);
        assert!(position.x >= -1536.0);
        assert!(position.x + size.width <= 0.0);
        assert!(position.y >= -10.0);
        assert!(position.y + size.height <= -10.0 + 864.0);
    }

    #[test]
    fn window_enforces_minimum_and_clamps_oversized_desire() {
        let (size, position) = fit_to_work_area(
            work_area(0.0, 0.0, 1920.0, 1080.0),
            LogicalSize::new(300.0, 200.0),
            LogicalSize::new(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT),
            1.0,
        );
        assert_close(size.width, 640.0);
        assert_close(size.height, 480.0);
        assert_close(position.x, 640.0);
        assert_close(position.y, 300.0);

        let (size, position) = fit_to_work_area(
            work_area(0.0, 0.0, 1280.0, 720.0),
            LogicalSize::new(1400.0, 900.0),
            LogicalSize::new(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT),
            1.0,
        );
        assert_close(size.width, 1280.0);
        assert_close(size.height, 720.0);
        assert_close(position.x, 0.0);
        assert_close(position.y, 0.0);
    }

    #[test]
    fn fractional_scale_snaps_centred_position_to_physical_pixels() {
        let (size, position) = fit(work_area(0.0, 0.0, 1919.0, 1079.0), 1.25);
        assert_close(size.width, 1200.0);
        assert_close(size.height, 760.0);
        assert_close(position.x * 1.25, (position.x * 1.25).round());
        assert_close(position.y * 1.25, (position.y * 1.25).round());
        assert!(position.x >= 0.0 && position.x + size.width <= 1919.0);
        assert!(position.y >= 0.0 && position.y + size.height <= 1079.0);
    }

    #[test]
    fn invalid_scale_falls_back_to_one() {
        let (size, position) = fit(work_area(0.0, 0.0, 1920.0, 1080.0), 0.0);
        assert_close(size.width, 1200.0);
        assert_close(size.height, 760.0);
        assert_close(position.x, 360.0);
        assert_close(position.y, 160.0);
    }
}
