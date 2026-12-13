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
  type ImageEditSource,
} from "@rescene/uploader";
import Taro from "@tarojs/taro";

import { MINIAPP_FILE_LIMIT, type ChosenFile } from "./upload";

/** Rendered offscreen in the page tree; the adapter owns the canvas content. */
export const IMAGE_EDIT_CANVAS_ID = "material-image-edit-canvas";
export const IMAGE_EDIT_CAPABILITY_MESSAGE = "当前微信版本无法编辑图片，请更新微信或使用普通上传";

const COPY_CHUNK_BYTES = 256 * 1024;
const IMAGE_LOAD_TIMEOUT_MS = 10_000;
const CANVAS_QUERY_ATTEMPTS = 10;
const CANVAS_QUERY_DELAY_MS = 50;
const FILE_LIMIT_LABEL = `${(MINIAPP_FILE_LIMIT / (1024 * 1024)).toFixed(1)}MB`;

/** A platform/build without the 2D canvas or export API must not fall back to the original. */
export class ImageEditCapabilityError extends Error {
  readonly code = "image_edit_unavailable";

  constructor() {
    super(IMAGE_EDIT_CAPABILITY_MESSAGE);
    this.name = "ImageEditCapabilityError";
  }
}

/** The exact editor result handed to preflight and the normal upload path. */
export type PreparedImageEdit = {
  file: ChosenFile;
  source: ImageEditSource;
  plan: ImageEditPlan;
  previewPath: string;
};

type MiniCanvasImage = {
  src: string;
  width: number;
  height: number;
  onload: (() => void) | null;
  onerror: (() => void) | null;
};

type MiniCanvas = {
  width: number;
  height: number;
  getContext(type: string): unknown;
  createImage(): MiniCanvasImage;
};

type OwnedResult = { files: readonly string[]; directory: string; batchRoot: string };

/**
 * WeChat exposes one mounted 2D canvas, so a cancelled encode must finish
 * releasing it before another generation starts. The lock survives remounts
 * because it lives with this module, not with the page component.
 */
let canvasFlight: Promise<unknown> = Promise.resolve();

function serialized<T>(task: () => Promise<T>): Promise<T> {
  const next = canvasFlight.then(task, task);
  canvasFlight = next.then(() => undefined, () => undefined);
  return next;
}

const preparedPaths = new WeakMap<PreparedImageEdit, OwnedResult>();

function errorText(reason: unknown): string {
  if (reason instanceof Error && reason.message) return reason.message;
  if (reason && typeof reason === "object" && "errMsg" in reason) {
    return String(reason.errMsg);
  }
  return String(reason);
}

function storageAware(reason: unknown): unknown {
  if (reason instanceof ImageEditCapabilityError) return reason;
  if (/maximum size of the file storage limit|storage limit|no space|存储空间不足|空间不足/i.test(errorText(reason))) {
    return new Error("设备存储空间不足，请清理后重试");
  }
  return reason;
}

function userDataRoot(): string {
  const env: unknown = Taro.env;
  const configured = env && typeof env === "object" && "USER_DATA_PATH" in env && typeof env.USER_DATA_PATH === "string"
    ? env.USER_DATA_PATH
    : undefined;
  return (configured ?? "wxfile://usr").replace(/\/+$/, "");
}

function editRoot(): string {
  return `${userDataRoot()}/rescene-image-edit/`;
}

function newBatchId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

function unlink(path: string): void {
  try {
    Taro.getFileSystemManager().unlinkSync(path);
  } catch {
    // Best effort: an orphan temp file must not fail the editor.
  }
}

function removeDirectory(path: string, recursive = false): void {
  try {
    Taro.getFileSystemManager().rmdirSync(path, recursive);
  } catch {
    // Another prepared result may still own a child, or it is already gone.
  }
}

function removeOwned(files: readonly string[], directory: string, batchRoot: string): void {
  for (const path of new Set(files)) unlink(path);
  removeDirectory(directory, true);
  // Only succeeds once every result directory in this batch is gone.
  removeDirectory(batchRoot);
}

/** Release the generated preview/output and its neutral decode input. */
export function releasePreparedImageEdit(result: PreparedImageEdit): void {
  const owned = preparedPaths.get(result);
  if (!owned) return;
  preparedPaths.delete(result);
  removeOwned(owned.files, owned.directory, owned.batchRoot);
}

function sourceSize(path: string, reported: number): number {
  let stats: unknown;
  try {
    stats = Taro.getFileSystemManager().statSync(path);
  } catch {
    throw new Error("图片文件不可读，请重新选择");
  }
  if (stats && typeof stats === "object" && "isFile" in stats && typeof stats.isFile === "function" && !stats.isFile()) {
    throw new Error("图片文件不可读，请重新选择");
  }
  const actual = stats && typeof stats === "object" && "size" in stats ? stats.size : undefined;
  const size = typeof actual === "number" ? actual : reported;
  if (!Number.isSafeInteger(size) || size <= 0) throw new Error("图片文件为空，请重新选择");
  if (size > MINIAPP_FILE_LIMIT) throw new Error(`原文件超过每个 ${FILE_LIMIT_LABEL} 的限制，请重新选择`);
  return size;
}

async function readSourceHeader(path: string, size: number, mimeType: ImageEditMime): Promise<ImageEditHeader> {
  const fs = Taro.getFileSystemManager();
  let fd: string;
  try {
    fd = fs.openSync({ filePath: path, flag: "r" });
  } catch (reason) {
    throw new Error(`图片文件不可读：${errorText(reason)}`);
  }
  try {
    return await readImageEditHeader(size, async (offset, length) => {
      const buffer = new ArrayBuffer(length);
      let read = 0;
      while (read < length) {
        const result = fs.readSync({ fd, arrayBuffer: buffer, offset: read, length: length - read, position: offset + read });
        if (result.bytesRead <= 0) break;
        read += result.bytesRead;
      }
      if (read !== length) throw new Error("无法解码图片");
      return new Uint8Array(buffer, 0, read);
    }, mimeType);
  } finally {
    try {
      fs.closeSync({ fd });
    } catch {
      // The header error is the useful one.
    }
  }
}

/**
 * Copy only the byte ranges that hold image data, dropping the APP1/eXIf block
 * that carries the EXIF orientation. Chunks are reused so a 24 MP photo never
 * needs a second full-size buffer.
 */
function copyWithoutExif(
  sourcePath: string,
  size: number,
  ranges: readonly (readonly [number, number])[],
  targetPath: string,
): void {
  const fs = Taro.getFileSystemManager();
  let sourceFd: string | null = null;
  let targetFd: string | null = null;
  try {
    sourceFd = fs.openSync({ filePath: sourcePath, flag: "r" });
    targetFd = fs.openSync({ filePath: targetPath, flag: "w" });
    const buffer = new ArrayBuffer(COPY_CHUNK_BYTES);
    let targetOffset = 0;
    for (const [start, end] of imageEditDecodeRanges(size, ranges)) {
      let offset = start;
      while (offset < end) {
        const length = Math.min(COPY_CHUNK_BYTES, end - offset);
        const read = fs.readSync({ fd: sourceFd, arrayBuffer: buffer, offset: 0, length, position: offset });
        if (read.bytesRead <= 0) throw new Error("图片文件已变更，请重新选择");
        let written = 0;
        while (written < read.bytesRead) {
          const write = fs.writeSync({
            fd: targetFd,
            data: buffer,
            offset: written,
            length: read.bytesRead - written,
            position: targetOffset,
          });
          if (write.bytesWritten <= 0) throw new Error("写入图片临时文件失败");
          written += write.bytesWritten;
          targetOffset += write.bytesWritten;
        }
        offset += read.bytesRead;
      }
    }
    const expected = size - ranges.reduce((total, [start, end]) => total + (end - start), 0);
    const stats: unknown = fs.statSync(targetPath);
    const copied = stats && typeof stats === "object" && "size" in stats ? stats.size : undefined;
    if (copied !== expected || targetOffset !== expected) {
      throw new Error("图片文件已变更，请重新选择");
    }
  } finally {
    if (targetFd !== null) {
      try { fs.closeSync({ fd: targetFd }); } catch { /* best effort */ }
    }
    if (sourceFd !== null) {
      try { fs.closeSync({ fd: sourceFd }); } catch { /* best effort */ }
    }
  }
}

function isCanvasNode(value: unknown): value is MiniCanvas {
  if (!value || typeof value !== "object") return false;
  return "getContext" in value
    && typeof value.getContext === "function"
    && "createImage" in value
    && typeof value.createImage === "function"
    && "width" in value
    && typeof value.width === "number"
    && "height" in value
    && typeof value.height === "number";
}

// The mini program runtime does not guarantee Promise.withResolvers.
function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function selectCanvas(): Promise<MiniCanvas> {
  if (typeof Taro.createSelectorQuery !== "function") throw new ImageEditCapabilityError();
  for (let attempt = 0; attempt < CANVAS_QUERY_ATTEMPTS; attempt++) {
    const node = await new Promise<unknown>((resolve) => {
      try {
        Taro.createSelectorQuery()
          .select(`#${IMAGE_EDIT_CANVAS_ID}`)
          .fields({ node: true, size: true })
          .exec((results) => {
            const first: unknown = Array.isArray(results) ? results[0] : undefined;
            resolve(first && typeof first === "object" && "node" in first ? first.node : null);
          });
      } catch {
        resolve(null);
      }
    });
    if (isCanvasNode(node)) return node;
    if (attempt < CANVAS_QUERY_ATTEMPTS - 1) await delay(CANVAS_QUERY_DELAY_MS);
  }
  throw new ImageEditCapabilityError();
}

function canvasContext(canvas: MiniCanvas): CanvasRenderingContext2D {
  let context: unknown;
  try {
    context = canvas.getContext("2d");
  } catch {
    context = null;
  }
  const required = ["drawImage", "clearRect", "save", "restore", "translate", "rotate", "scale", "fillRect"];
  if (!context || typeof context !== "object") throw new ImageEditCapabilityError();
  if (!required.every((name) => typeof Reflect.get(context, name) === "function")) throw new ImageEditCapabilityError();
  // Runtime-checked 2D context; WeChat does not expose the DOM class type.
  return context as CanvasRenderingContext2D;
}

function configureCanvas(canvas: MiniCanvas, width: number, height: number): void {
  try {
    canvas.width = width;
    canvas.height = height;
  } catch {
    throw new Error("图片尺寸过大，无法在本机处理，请选择较短的最长边");
  }
}

function resetCanvas(canvas: MiniCanvas): void {
  try {
    canvas.width = 1;
    canvas.height = 1;
  } catch {
    // Releasing the backing store is best effort.
  }
}

function loadCanvasImage(canvas: MiniCanvas, src: string): Promise<MiniCanvasImage> {
  let image: MiniCanvasImage;
  try {
    image = canvas.createImage();
  } catch {
    throw new ImageEditCapabilityError();
  }
  return new Promise((resolve, reject) => {
    let settled = false;
    const cleanup = () => {
      clearTimeout(timer);
      image.onload = null;
      image.onerror = null;
    };
    const finish = (error?: Error) => {
      if (settled) return;
      settled = true;
      cleanup();
      if (error) reject(error);
      else resolve(image);
    };
    const timer = setTimeout(() => finish(new Error("图片加载超时，请重试")), IMAGE_LOAD_TIMEOUT_MS);
    image.onload = () => finish();
    image.onerror = () => finish(new Error("无法解码图片"));
    try {
      image.src = src;
    } catch {
      finish(new Error("无法解码图片"));
    }
  });
}

function drawTransformed(
  context: CanvasRenderingContext2D,
  image: MiniCanvasImage,
  orientation: ImageEditHeader["orientation"],
  quarterTurns: ImageEditOptions["quarterTurns"],
  width: number,
  height: number,
): void {
  const step = imageEditOrientation(orientation);
  const orientationWidth = step.quarterTurns % 2 === 0 ? image.width : image.height;
  const orientationHeight = step.quarterTurns % 2 === 0 ? image.height : image.width;
  const userOdd = quarterTurns % 2 === 1;
  // The rounded target dimensions are authoritative, so each axis fills the canvas exactly.
  const scaleX = (userOdd ? height : width) / orientationWidth;
  const scaleY = (userOdd ? width : height) / orientationHeight;
  context.save();
  try {
    context.translate(width / 2, height / 2);
    // The user's rotation is outermost; the EXIF rotation and its mirror are innermost.
    context.rotate((quarterTurns * Math.PI) / 2);
    if (step.flip === "horizontal") context.scale(-1, 1);
    else if (step.flip === "vertical") context.scale(1, -1);
    context.scale(scaleX, scaleY);
    context.rotate((step.quarterTurns * Math.PI) / 2);
    const drawable = image as unknown as CanvasImageSource;
    context.drawImage(drawable, -image.width / 2, -image.height / 2, image.width, image.height);
  } finally {
    context.restore();
  }
}

type RenderRequest = {
  path: string;
  rawWidth: number;
  rawHeight: number;
  orientation: ImageEditHeader["orientation"];
  quarterTurns: ImageEditOptions["quarterTurns"];
  width: number;
  height: number;
  mimeType: ImageEditMime;
};

async function renderToCanvas(canvas: MiniCanvas, request: RenderRequest): Promise<void> {
  configureCanvas(canvas, request.width, request.height);
  const context = canvasContext(canvas);
  if (typeof context.setTransform === "function") context.setTransform(1, 0, 0, 1, 0, 0);
  context.clearRect(0, 0, request.width, request.height);
  if (request.mimeType === "image/jpeg") {
    // JPEG has no alpha; white matches the browser editor's opaque background.
    context.fillStyle = "#fff";
    context.fillRect(0, 0, request.width, request.height);
  }
  const image = await loadCanvasImage(canvas, request.path);
  try {
    if (image.width !== request.rawWidth || image.height !== request.rawHeight) throw new Error("无法解码图片");
    drawTransformed(context, image, request.orientation, request.quarterTurns, request.width, request.height);
  } finally {
    // The canvas image has no explicit close API; dropping it lets the runtime collect it.
    image.onload = null;
    image.onerror = null;
  }
}

async function encodeCanvas(canvas: MiniCanvas, width: number, height: number, mimeType: ImageEditMime): Promise<string> {
  if (typeof Taro.canvasToTempFilePath !== "function") throw new ImageEditCapabilityError();
  const canvasNode = canvas as unknown as Taro.Canvas;
  try {
    const result = await Taro.canvasToTempFilePath({
      canvas: canvasNode,
      x: 0,
      y: 0,
      width,
      height,
      destWidth: width,
      destHeight: height,
      fileType: mimeType === "image/jpeg" ? "jpg" : "png",
      quality: IMAGE_EDIT_JPEG_QUALITY,
    });
    if (!result?.tempFilePath) throw new Error("图片编码为空");
    return result.tempFilePath;
  } catch (reason) {
    if (reason instanceof ImageEditCapabilityError) throw reason;
    throw new Error(`图片编码失败：${errorText(reason)}`);
  }
}

function validateEncoded(path: string, mimeType: ImageEditMime, enforceLimit: boolean): number {
  const fs = Taro.getFileSystemManager();
  let stats: unknown;
  try {
    stats = fs.statSync(path);
  } catch {
    throw new Error("图片输出不可读");
  }
  const actual = stats && typeof stats === "object" && "size" in stats ? stats.size : undefined;
  const size = typeof actual === "number" ? actual : 0;
  if (!Number.isSafeInteger(size) || size <= 0) throw new Error("图片输出为空");
  if (enforceLimit && size > MINIAPP_FILE_LIMIT) {
    throw new Error(`输出文件超过每个 ${FILE_LIMIT_LABEL} 的限制，请选择较短的最长边或 JPG 后重试`);
  }
  let signature: Uint8Array;
  let fd: string | null = null;
  try {
    fd = fs.openSync({ filePath: path, flag: "r" });
    const buffer = new ArrayBuffer(Math.min(size, 8));
    const read = fs.readSync({ fd, arrayBuffer: buffer, offset: 0, length: buffer.byteLength, position: 0 });
    signature = new Uint8Array(buffer, 0, read.bytesRead);
  } catch {
    throw new Error("图片输出不可读");
  } finally {
    if (fd !== null) {
      try { fs.closeSync({ fd }); } catch { /* best effort */ }
    }
  }
  if (!matchesMediaHeader(mimeType, signature)) throw new Error("图片输出格式不符");
  return size;
}

async function prepareOne(
  file: ChosenFile,
  options: ImageEditOptions,
  batchRoot: string,
  index: number,
  getCanvas: () => Promise<MiniCanvas>,
  isCurrent: () => boolean,
): Promise<PreparedImageEdit> {
  const directory = `${batchRoot}${index}/`;
  const owned = new Set<string>();
  let canvas: MiniCanvas | null = null;
  try {
    if (!isCurrent()) throw new Error("已取消");
    const mimeType = imageEditMime(file.name);
    const size = sourceSize(file.path, file.size);
    const header = await readSourceHeader(file.path, size, mimeType);
    assertImageEditSourceSize(header.width, header.height);
    const source: ImageEditSource = {
      name: file.name,
      ...orientedImageEditSize(header),
      mimeType,
    };
    const plan = planImageEdit(source, options);
    if (plan.changed) assertImageEditCanvasSize(plan.width, plan.height);
    if (!isCurrent()) throw new Error("已取消");
    canvas = await getCanvas();
    if (!isCurrent()) throw new Error("已取消");

    Taro.getFileSystemManager().mkdirSync(directory, true);
    let neutralPath: string | null = null;
    if (header.orientation !== 1) {
      const extension = mimeType === "image/jpeg" ? "jpg" : "png";
      neutralPath = `${directory}input.${extension}`;
      owned.add(neutralPath);
      copyWithoutExif(file.path, size, header.exifRanges, neutralPath);
    }
    if (!isCurrent()) throw new Error("已取消");

    if (!plan.changed) {
      // Verify decodability and make a neutral 480 px preview while the source
      // bytes themselves remain the upload result.
      const preview = fitImageEditSize(source.width, source.height, IMAGE_EDIT_PREVIEW_SIDE);
      await renderToCanvas(canvas, {
        path: neutralPath ?? file.path,
        rawWidth: header.width,
        rawHeight: header.height,
        orientation: header.orientation,
        quarterTurns: 0,
        width: preview.width,
        height: preview.height,
        mimeType,
      });
      if (neutralPath) {
        unlink(neutralPath);
        owned.delete(neutralPath);
        neutralPath = null;
      }
      if (!isCurrent()) throw new Error("已取消");
      const previewPath = await encodeCanvas(canvas, preview.width, preview.height, mimeType);
      owned.add(previewPath);
      validateEncoded(previewPath, mimeType, false);
      if (!isCurrent()) throw new Error("已取消");
      const result: PreparedImageEdit = {
        file: { ...file, size },
        source,
        plan,
        previewPath,
      };
      preparedPaths.set(result, { files: [...owned], directory, batchRoot });
      return result;
    }

    await renderToCanvas(canvas, {
      path: neutralPath ?? file.path,
      rawWidth: header.width,
      rawHeight: header.height,
      orientation: header.orientation,
      quarterTurns: options.quarterTurns,
      width: plan.width,
      height: plan.height,
      mimeType: plan.mimeType,
    });
    if (neutralPath) {
      unlink(neutralPath);
      owned.delete(neutralPath);
      neutralPath = null;
    }
    if (!isCurrent()) throw new Error("已取消");
    const outputPath = await encodeCanvas(canvas, plan.width, plan.height, plan.mimeType);
    owned.add(outputPath);
    const outputSize = validateEncoded(outputPath, plan.mimeType, true);
    if (!isCurrent()) throw new Error("已取消");
    const result: PreparedImageEdit = {
      file: {
        path: outputPath,
        name: plan.name,
        size: outputSize,
        contentType: plan.mimeType,
      },
      source,
      plan,
      previewPath: outputPath,
    };
    preparedPaths.set(result, { files: [...owned], directory, batchRoot });
    return result;
  } catch (reason) {
    removeOwned([...owned], directory, batchRoot);
    throw storageAware(reason);
  } finally {
    // Every await, including the encode, has settled before the backing store is released.
    if (canvas) resetCanvas(canvas);
  }
}

/**
 * Prepare the batch one file at a time on the single mounted canvas. A cancelled
 * or superseded batch releases what it already produced and returns `null`.
 */
export async function prepareChosenImageEditBatch(
  files: readonly ChosenFile[],
  options: ImageEditOptions,
  isCurrent: () => boolean,
  onProgress: (done: number, total: number) => void,
): Promise<PreparedImageEdit[] | null> {
  const batchRoot = `${editRoot()}${newBatchId()}/`;
  return serialized(async () => {
    if (!isCurrent()) return null;
    let canvas: MiniCanvas | null = null;
    const canvasForBatch = async () => {
      canvas ??= await selectCanvas();
      return canvas;
    };
    try {
      return await prepareImageEditBatch(
        files.map((file, index) => ({ file, index })),
        async ({ file, index }) => {
          try {
            return await prepareOne(file, options, batchRoot, index, canvasForBatch, isCurrent);
          } catch (reason) {
            if (reason instanceof ImageEditCapabilityError) throw reason;
            const message = errorText(reason).trim() || "无法处理图片";
            throw new Error(message.startsWith(`${file.name}：`) ? message : `${file.name}：${message}`);
          }
        },
        isCurrent,
        releasePreparedImageEdit,
        onProgress,
      );
    } finally {
      removeDirectory(batchRoot);
    }
  });
}
