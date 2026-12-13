import { matchesMediaHeader, mediaType } from "./media-preflight";

export type ImageEditMime = "image/jpeg" | "image/png";
export type ImageEditOptions = {
  quarterTurns: 0 | 1 | 2 | 3;
  maxSide: null | 1600 | 2400 | 3200;
  format: "original" | "jpeg" | "png";
};
export type ImageEditSource = { name: string; width: number; height: number; mimeType: ImageEditMime };
export type ImageEditPlan = ImageEditSource & { changed: boolean };

export const DEFAULT_IMAGE_EDIT: Readonly<ImageEditOptions> = { quarterTurns: 0, maxSide: null, format: "original" };
export const IMAGE_EDIT_PREVIEW_SIDE = 480;
export const IMAGE_EDIT_JPEG_QUALITY = 0.95;
export const IMAGE_EDIT_HELP = "设置应用到本批图片。原文件不会修改；重新编码的副本不会保留 EXIF。JPG 不支持透明度，请检查预览。";
export const IMAGE_EDIT_DIRTY = "设置已更改，请重新生成预览";
export const IMAGE_EDIT_UNCHANGED = "这些设置不会改变所选图片。请调整设置或使用普通上传。";
export const IMAGE_EDIT_BAD_FORMAT = "文件格式不受支持或内容与扩展名不符";
export const IMAGE_EDIT_BAD_HEADER = "无法解码图片";

export function imageEditMime(name: string): ImageEditMime {
  const mime = mediaType(name);
  if (mime !== "image/jpeg" && mime !== "image/png") throw new Error(IMAGE_EDIT_BAD_FORMAT);
  return mime;
}

export function assertImageEditSourceSize(width: number, height: number): void {
  if (width <= 0 || height <= 0) throw new Error(IMAGE_EDIT_BAD_HEADER);
  if (width > 8192 || height > 8192 || width * height > 24_000_000) {
    throw new Error("源图片超过 2400 万像素或最长边超过 8192 px，请使用普通上传");
  }
}

export function assertImageEditCanvasSize(width: number, height: number): void {
  if (width > 4096 || height > 4096) throw new Error("处理后的图片最长边超过 4096 px，请选择较短的最长边");
}

export function fitImageEditSize(width: number, height: number, maxSide: number | null): { width: number; height: number } {
  const longest = Math.max(width, height);
  if (maxSide === null || longest <= maxSide) return { width, height };
  return {
    width: Math.max(1, Math.round((width / longest) * maxSide)),
    height: Math.max(1, Math.round((height / longest) * maxSide)),
  };
}

export function planImageEdit(source: ImageEditSource, options: ImageEditOptions): ImageEditPlan {
  const odd = options.quarterTurns % 2 !== 0;
  const { width, height } = fitImageEditSize(odd ? source.height : source.width, odd ? source.width : source.height, options.maxSide);
  const mimeType = options.format === "original" ? source.mimeType : options.format === "jpeg" ? "image/jpeg" : "image/png";
  const changed = options.quarterTurns !== 0 || width !== source.width || height !== source.height || mimeType !== source.mimeType;
  const name = changed ? `${source.name.replace(/\.[^.]+$/, "")}-edited.${mimeType === "image/jpeg" ? "jpg" : "png"}` : source.name;
  return { name, width, height, mimeType, changed };
}

export function imageEditFormat(mimeType: ImageEditMime): "JPG" | "PNG" {
  return mimeType === "image/jpeg" ? "JPG" : "PNG";
}

export type ImageEditOrientation = 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8;
export type ImageEditRange = readonly [start: number, end: number];
export type ImageEditHeader = {
  width: number;
  height: number;
  orientation: ImageEditOrientation;
  exifRanges: ImageEditRange[];
};
type ReadImageBytes = (offset: number, length: number) => Promise<Uint8Array>;

const ORIENTATION_STEPS = [
  { quarterTurns: 0, flip: null },
  { quarterTurns: 0, flip: "horizontal" },
  { quarterTurns: 2, flip: null },
  { quarterTurns: 0, flip: "vertical" },
  { quarterTurns: 1, flip: "horizontal" },
  { quarterTurns: 1, flip: null },
  { quarterTurns: 1, flip: "vertical" },
  { quarterTurns: 3, flip: null },
] as const;

// Apply the flip in the rotated coordinate system, before any user rotation.
export function imageEditOrientation(orientation: ImageEditOrientation) {
  return ORIENTATION_STEPS[orientation - 1];
}

export function orientedImageEditSize({ width, height, orientation }: ImageEditHeader): { width: number; height: number } {
  return orientation >= 5 ? { width: height, height: width } : { width, height };
}

export function* imageEditDecodeRanges(size: number, exifRanges: readonly ImageEditRange[]): Generator<ImageEditRange> {
  let start = 0;
  for (const [exifStart, exifEnd] of exifRanges) {
    if (exifStart > start) yield [start, exifStart];
    start = exifEnd;
  }
  if (start < size) yield [start, size];
}

function invalidHeader(): never {
  throw new Error(IMAGE_EDIT_BAD_HEADER);
}

function view(bytes: Uint8Array): DataView {
  return new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
}

async function readTiffOrientation(read: ReadImageBytes, start: number, end: number) {
  if (end - start < 8) return;
  const head = view(await read(start, 8));
  const order = head.getUint16(0);
  if (order !== 0x4949 && order !== 0x4d4d) return;
  const little = order === 0x4949;
  if (head.getUint16(2, little) !== 42) return;
  const ifd = start + head.getUint32(4, little);
  if (ifd < start + 8 || ifd + 2 > end) return;
  const count = view(await read(ifd, 2)).getUint16(0, little);
  if (ifd + 2 + 12 * count + 4 > end) return;

  // Read directory entries, not the metadata they point to.
  for (let i = 0; i < count; i += 64) {
    const entries = view(await read(ifd + 2 + 12 * i, 12 * Math.min(64, count - i)));
    for (let j = 0; j < entries.byteLength; j += 12) {
      if (entries.getUint16(j, little) !== 0x0112 || entries.getUint16(j + 2, little) !== 3 || entries.getUint32(j + 4, little) !== 1) continue;
      const value = entries.getUint16(j + 8, little);
      if (value >= 1 && value <= 8) return value as ImageEditOrientation;
    }
  }
}

async function readJpegEditHeader(size: number, read: ReadImageBytes): Promise<ImageEditHeader> {
  let offset = 2;
  let width = 0;
  let height = 0;
  let orientation: ImageEditOrientation | undefined;
  const exifRanges: ImageEditRange[] = [];
  for (let count = 0; count < 4096; count++) {
    const [prefix, marker] = await read(offset, 2);
    if (prefix !== 0xff || marker === 0 || marker === 0xd8) invalidHeader();
    if (marker === 0xff) {
      offset++;
      continue;
    }
    if (marker === 0xd9) invalidHeader();
    if (marker === 0x01 || (marker >= 0xd0 && marker <= 0xd7)) {
      offset += 2;
      continue;
    }
    const length = view(await read(offset + 2, 2)).getUint16(0);
    const end = offset + 2 + length;
    if (length < 2 || end > size) invalidHeader();
    if (marker === 0xda) {
      if (!width || !height || end >= size) invalidHeader();
      return { width, height, orientation: orientation ?? 1, exifRanges };
    }
    if (!width && marker >= 0xc0 && marker <= 0xcf && marker !== 0xc4 && marker !== 0xc8 && marker !== 0xcc) {
      if (length < 8) invalidHeader();
      const frame = view(await read(offset + 5, 4));
      height = frame.getUint16(0);
      width = frame.getUint16(2);
      if (!width || !height) invalidHeader();
    } else if (marker === 0xe1 && length >= 8) {
      const tag = view(await read(offset + 4, 6));
      if (tag.getUint32(0) === 0x45786966 && tag.getUint16(4) === 0) {
        exifRanges.push([offset, end]);
        orientation ??= await readTiffOrientation(read, offset + 10, end);
      }
    }
    offset = end;
  }
  return invalidHeader();
}

async function readPngEditHeader(size: number, read: ReadImageBytes): Promise<ImageEditHeader> {
  const ihdr = view(await read(8, 25));
  if (ihdr.getUint32(0) !== 13 || ihdr.getUint32(4) !== 0x49484452) invalidHeader();
  const width = ihdr.getUint32(8);
  const height = ihdr.getUint32(12);
  if (!width || !height) invalidHeader();

  let offset = 33;
  let orientation: ImageEditOrientation | undefined;
  const exifRanges: ImageEditRange[] = [];
  for (let count = 1; count < 4096; count++) {
    const chunk = view(await read(offset, 8));
    const length = chunk.getUint32(0);
    const tag = chunk.getUint32(4);
    const end = offset + 12 + length;
    if (length > 0x7fffffff || end > size) invalidHeader();
    if (tag === 0x49454e44) {
      if (length !== 0) invalidHeader();
      return { width, height, orientation: orientation ?? 1, exifRanges };
    }
    if (tag === 0x65584966) {
      exifRanges.push([offset, end]);
      orientation ??= await readTiffOrientation(read, offset + 8, end - 4);
    }
    offset = end;
  }
  return invalidHeader();
}

export async function readImageEditHeader(size: number, read: ReadImageBytes, expectedMime?: ImageEditMime): Promise<ImageEditHeader> {
  if (!Number.isSafeInteger(size) || size <= 0) invalidHeader();
  const boundedRead: ReadImageBytes = async (offset, length) => {
    if (offset < 0 || offset > size - length) invalidHeader();
    const bytes = await read(offset, length);
    if (bytes.byteLength !== length) invalidHeader();
    return bytes;
  };
  const signature = await boundedRead(0, Math.min(size, 8));
  if (expectedMime && !matchesMediaHeader(expectedMime, signature)) throw new Error(IMAGE_EDIT_BAD_FORMAT);
  if (matchesMediaHeader("image/jpeg", signature)) return readJpegEditHeader(size, boundedRead);
  if (matchesMediaHeader("image/png", signature)) return readPngEditHeader(size, boundedRead);
  throw new Error(IMAGE_EDIT_BAD_FORMAT);
}

export async function prepareImageEditBatch<T, R>(
  files: readonly T[],
  run: (file: T) => Promise<R>,
  isCurrent: () => boolean,
  release: (result: R) => void | Promise<void>,
  onProgress: (done: number, total: number) => void,
): Promise<R[] | null> {
  const results: R[] = [];
  let handedOff = false;
  try {
    if (!isCurrent()) return null;
    onProgress(0, files.length);
    for (const file of files) {
      if (!isCurrent()) return null;
      results.push(await run(file));
      if (!isCurrent()) return null;
      onProgress(results.length, files.length);
    }
    if (!isCurrent()) return null;
    handedOff = true;
    return results;
  } catch (error) {
    if (isCurrent()) throw error;
    return null;
  } finally {
    if (!handedOff) {
      for (const result of results) {
        try {
          await release(result);
        } catch {
          // A failed deletion must not hide the encoding error or skip other files.
        }
      }
    }
  }
}
