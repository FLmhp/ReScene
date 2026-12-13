import {
  IMAGE_EDIT_JPEG_QUALITY,
  IMAGE_EDIT_PREVIEW_SIDE,
  assertImageEditCanvasSize,
  assertImageEditSourceSize,
  fitImageEditSize,
  imageEditDecodeRanges,
  imageEditMime,
  imageEditOrientation,
  matchesMediaHeader,
  orientedImageEditSize,
  planImageEdit,
  prepareImageEditBatch,
  readImageEditHeader,
  type ImageEditHeader,
  type ImageEditMime,
  type ImageEditOptions,
  type ImageEditPlan,
} from "@rescene/uploader";
import { Directory, File, FileMode, Paths } from "expo-file-system";
import * as FileSystem from "expo-file-system/legacy";
import { FlipType, ImageManipulator, SaveFormat } from "expo-image-manipulator";

import {
  isOutOfSpaceError,
  removePrivateCacheFile,
  requireFreeSpace,
  StorageShortageError,
  type PickedFile,
} from "./upload";

/** The exact editor output handed to the normal preflight and upload path. */
export type PreparedImageEdit = {
  file: PickedFile;
  plan: ImageEditPlan;
  sourceWidth: number;
  sourceHeight: number;
  sourceMimeType: ImageEditMime;
  previewUri: string;
  changed: boolean;
  /** Private cache directory owned by this one result. */
  directory: string;
};

const COPY_CHUNK_BYTES = 1024 * 1024;
const SAVE_HEADROOM = 1024 * 1024;

/**
 * The editor holds one native image pipeline at a time. Android can run out of
 * memory when two 24 MP decodes overlap, and a cancelled encode must finish
 * releasing its context before the next generation starts.
 */
let nativeFlight: Promise<unknown> = Promise.resolve();

function serialized<T>(task: () => Promise<T>): Promise<T> {
  const next = nativeFlight.then(task, task);
  nativeFlight = next.then(() => undefined, () => undefined);
  return next;
}

function storageAware(error: unknown): unknown {
  if (error instanceof StorageShortageError) return error;
  return isOutOfSpaceError(error) ? new StorageShortageError() : error;
}

function withSlash(uri: string): string {
  return uri.endsWith("/") ? uri : `${uri}/`;
}

function editRootUri(): string {
  return withSlash(new Directory(Paths.cache, "rescene-image-edit").uri);
}

export function newImageEditBatchId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

export function imageEditBatchDirectory(batchId: string): string {
  return `${editRootUri()}${batchId}/`;
}

function isOwnedEditPath(uri: string): boolean {
  return withSlash(uri).startsWith(editRootUri());
}

/** Delete a generated editor directory; never a picker copy or managed media path. */
export async function removeImageEditDirectory(uri: string): Promise<void> {
  if (!isOwnedEditPath(uri)) return;
  try { await FileSystem.deleteAsync(uri, { idempotent: true }); } catch { /* already released */ }
}

export async function removeImageEditBatch(batchId: string): Promise<void> {
  await removeImageEditDirectory(imageEditBatchDirectory(batchId));
}

/** Picker copies are private cache files; this leaves managed queue copies untouched. */
export async function removePickedCacheUris(uris: readonly string[]): Promise<void> {
  for (const uri of uris) await removePrivateCacheFile(uri);
}

export async function removePickedImageFiles(files: readonly PickedFile[]): Promise<void> {
  await removePickedCacheUris(files.map((file) => file.uri));
}

/** Release the preview/output directory of each prepared result. */
export async function releasePreparedImageEdits(results: readonly PreparedImageEdit[]): Promise<void> {
  for (const result of results) await removeImageEditDirectory(result.directory);
}

function extensionOf(mimeType: ImageEditMime): "jpg" | "png" {
  return mimeType === "image/jpeg" ? "jpg" : "png";
}

async function readSourceHeader(file: PickedFile, mimeType: ImageEditMime): Promise<{ size: number; header: ImageEditHeader }> {
  const source = new File(file.uri);
  if (!source.exists) throw new Error("图片文件不可读，请重新选择");
  const size = source.size;
  if (!Number.isSafeInteger(size) || size <= 0) throw new Error("图片文件为空，请重新选择");
  const handle = source.open(FileMode.ReadOnly);
  try {
    const header = await readImageEditHeader(size, async (offset, length) => {
      handle.offset = offset;
      return handle.readBytes(length);
    }, mimeType);
    return { size, header };
  } finally {
    handle.close();
  }
}

/**
 * Copy only the image ranges, dropping the EXIF/eXIf block that carries the
 * orientation the editor applies itself. The temporary file is deleted as soon
 * as the native decoder has rendered it.
 */
async function copyWithoutExif(sourceUri: string, size: number, ranges: readonly (readonly [number, number])[], target: File): Promise<void> {
  requireFreeSpace(size + SAVE_HEADROOM);
  const reader = new File(sourceUri).open(FileMode.ReadOnly);
  try {
    target.create({ intermediates: true, overwrite: true });
    const writer = target.open(FileMode.Truncate);
    try {
      for (const [start, end] of imageEditDecodeRanges(size, ranges)) {
        reader.offset = start;
        let remaining = end - start;
        while (remaining > 0) {
          const chunk = await reader.readBytes(Math.min(COPY_CHUNK_BYTES, remaining));
          if (!chunk.length) throw new Error("图片文件已变更，请重新选择");
          await writer.writeBytes(chunk);
          remaining -= chunk.length;
        }
      }
    } finally {
      writer.close();
    }
  } finally {
    reader.close();
  }
}

async function claimSaved(uri: string, directory: Directory, name: string): Promise<string> {
  const target = new File(directory, name);
  const source = new File(uri);
  const sourceUri = source.uri;
  try {
    await source.move(target);
    return target.uri;
  } catch {
    try {
      await FileSystem.copyAsync({ from: sourceUri, to: target.uri });
      return target.uri;
    } finally {
      await removePrivateCacheFile(sourceUri);
    }
  }
}

async function assertMediaFile(uri: string, mimeType: ImageEditMime): Promise<number> {
  const file = new File(uri);
  if (!file.exists) throw new Error("图片输出不可读");
  const size = file.size;
  if (!Number.isSafeInteger(size) || size <= 0) throw new Error("图片输出为空");
  const handle = file.open(FileMode.ReadOnly);
  let signature: Uint8Array;
  try {
    signature = await handle.readBytes(8);
  } finally {
    handle.close();
  }
  if (!matchesMediaHeader(mimeType, signature)) throw new Error("图片输出格式不符");
  return size;
}

type RenderSource = {
  uri: string;
  /** Decoded pixel dimensions before EXIF orientation. */
  width: number;
  height: number;
  orientation: ImageEditHeader["orientation"];
  /** User rotation only; EXIF orientation is applied separately. */
  quarterTurns: ImageEditOptions["quarterTurns"];
  targetWidth: number;
  targetHeight: number;
};

/**
 * Resize in decode coordinates (swapped when the total rotation is odd), then
 * apply the EXIF transform followed by the user rotation. JPEG keeps the
 * shared 0.95 quality; PNG keeps alpha.
 */
async function renderSource(
  source: RenderSource,
  mimeType: ImageEditMime,
  directory: Directory,
  name: string,
  downsampleDecode: boolean,
  isCurrent: () => boolean,
  onDecoded?: () => Promise<void>,
): Promise<{ uri: string; size: number }> {
  return serialized(async () => {
    if (!isCurrent()) throw new Error("已取消");
    requireFreeSpace(SAVE_HEADROOM);
    const step = imageEditOrientation(source.orientation);
    const totalTurns = (step.quarterTurns + source.quarterTurns) % 4;
    const decodeWidth = totalTurns % 2 === 1 ? source.targetHeight : source.targetWidth;
    const decodeHeight = totalTurns % 2 === 1 ? source.targetWidth : source.targetHeight;
    const resized = decodeWidth !== source.width || decodeHeight !== source.height;
    const loadOptions = downsampleDecode && resized
      ? { maxWidth: decodeWidth, maxHeight: decodeHeight }
      : undefined;
    const context = ImageManipulator.manipulate(source.uri, loadOptions);
    try {
      // A no-op resize is skipped so an unchanged photo is not re-sampled.
      if (resized) context.resize({ width: decodeWidth, height: decodeHeight });
      if (step.quarterTurns) context.rotate(step.quarterTurns * 90);
      if (step.flip === "horizontal") context.flip(FlipType.Horizontal);
      else if (step.flip === "vertical") context.flip(FlipType.Vertical);
      if (source.quarterTurns) context.rotate(source.quarterTurns * 90);

      const image = await context.renderAsync();
      try {
        if (onDecoded) {
          try { await onDecoded(); } catch { /* release is best effort */ }
        }
        if (image.width !== source.targetWidth || image.height !== source.targetHeight) throw new Error("图片尺寸校验失败");
        if (!isCurrent()) throw new Error("已取消");
        const saved = await image.saveAsync({
          compress: IMAGE_EDIT_JPEG_QUALITY,
          format: mimeType === "image/jpeg" ? SaveFormat.JPEG : SaveFormat.PNG,
        });
        let claimed: string | null = null;
        try {
          if (saved.width !== source.targetWidth || saved.height !== source.targetHeight) throw new Error("图片尺寸校验失败");
          if (!isCurrent()) throw new Error("已取消");
          claimed = await claimSaved(saved.uri, directory, name);
          const size = await assertMediaFile(claimed, mimeType);
          return { uri: claimed, size };
        } finally {
          if (!claimed) await removePrivateCacheFile(saved.uri);
        }
      } finally {
        image.release();
      }
    } finally {
      context.release();
    }
  });
}

async function prepareOne(
  file: PickedFile,
  options: ImageEditOptions,
  directoryUri: string,
  isCurrent: () => boolean,
): Promise<PreparedImageEdit> {
  const mimeType = imageEditMime(file.name);
  const directory = new Directory(directoryUri);
  let owned = false;
  try {
    const { size, header } = await readSourceHeader(file, mimeType);
    assertImageEditSourceSize(header.width, header.height);
    const oriented = orientedImageEditSize(header);
    const plan = planImageEdit({ name: file.name, width: oriented.width, height: oriented.height, mimeType }, options);
    if (plan.changed) assertImageEditCanvasSize(plan.width, plan.height);
    if (!isCurrent()) throw new Error("已取消");

    directory.create({ intermediates: true, idempotent: true });
    owned = true;
    const extension = extensionOf(plan.mimeType);
    let neutral: File | null = null;
    const releaseNeutral = async () => {
      if (!neutral) return;
      const released = neutral;
      neutral = null;
      await removePrivateCacheFile(released.uri);
    };
    try {
      let inputUri = file.uri;
      if (header.orientation !== 1) {
        neutral = new File(directory, `input.${extensionOf(mimeType)}`);
        await copyWithoutExif(file.uri, size, header.exifRanges, neutral);
        inputUri = neutral.uri;
      }

      if (!plan.changed) {
        // Verify decodability and build a neutral preview even though the
        // original bytes will be uploaded unchanged.
        const preview = fitImageEditSize(oriented.width, oriented.height, IMAGE_EDIT_PREVIEW_SIDE);
        const rendered = await renderSource({
          uri: inputUri,
          width: header.width,
          height: header.height,
          orientation: header.orientation,
          quarterTurns: 0,
          targetWidth: preview.width,
          targetHeight: preview.height,
        }, plan.mimeType, directory, `preview.${extension}`, true, isCurrent, releaseNeutral);
        return {
          file: { uri: file.uri, name: file.name, mimeType, size },
          plan,
          sourceWidth: oriented.width,
          sourceHeight: oriented.height,
          sourceMimeType: mimeType,
          previewUri: rendered.uri,
          changed: false,
          directory: directoryUri,
        };
      }

      const output = await renderSource({
        uri: inputUri,
        width: header.width,
        height: header.height,
        orientation: header.orientation,
        quarterTurns: options.quarterTurns,
        targetWidth: plan.width,
        targetHeight: plan.height,
      }, plan.mimeType, directory, `output.${extension}`, false, isCurrent, releaseNeutral);

      const preview = fitImageEditSize(plan.width, plan.height, IMAGE_EDIT_PREVIEW_SIDE);
      const rendered = await renderSource({
        uri: output.uri,
        width: plan.width,
        height: plan.height,
        orientation: 1,
        quarterTurns: 0,
        targetWidth: preview.width,
        targetHeight: preview.height,
      }, plan.mimeType, directory, `preview.${extension}`, true, isCurrent);
      if (!isCurrent()) throw new Error("已取消");
      return {
        file: { uri: output.uri, name: plan.name, mimeType: plan.mimeType, size: output.size },
        plan,
        sourceWidth: oriented.width,
        sourceHeight: oriented.height,
        sourceMimeType: mimeType,
        previewUri: rendered.uri,
        changed: true,
        directory: directoryUri,
      };
    } finally {
      if (neutral) await removePrivateCacheFile(neutral.uri);
    }
  } catch (error) {
    if (owned) await removeImageEditDirectory(directoryUri);
    throw storageAware(error);
  }
}

/**
 * Prepare a batch sequentially. A cancelled or superseded batch releases every
 * result it already produced; a late native result is released and never
 * returned to the editor.
 */
export async function prepareImageEditFiles(
  files: readonly PickedFile[],
  options: ImageEditOptions,
  batchId: string,
  runId: number,
  isCurrent: () => boolean,
  onProgress: (done: number, total: number) => void,
): Promise<PreparedImageEdit[] | null> {
  const runDirectory = `${imageEditBatchDirectory(batchId)}run-${runId}/`;
  const items = files.map((file, index) => ({ file, index }));
  return prepareImageEditBatch(
    items,
    async ({ file, index }) => {
      try {
        return await prepareOne(file, options, `${runDirectory}${index}/`, isCurrent);
      } catch (error) {
        if (error instanceof StorageShortageError) throw error;
        const message = error instanceof Error ? error.message : "无法处理图片";
        throw new Error(`${file.name}：${message}`);
      }
    },
    isCurrent,
    (result) => removeImageEditDirectory(result.directory),
    onProgress,
  );
}
