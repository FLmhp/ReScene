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
  type ImageEditMime,
  type ImageEditOptions,
  type ImageEditOrientation,
  type ImageEditPlan,
  type ImageEditRange,
  type ImageEditSource,
} from "@rescene/uploader";

export type PreparedImageEdit = {
  /** The exact bytes handed to the normal upload path. */
  file: File;
  plan: ImageEditPlan;
  source: ImageEditSource;
  preview: {
    file: File;
    width: number;
    height: number;
    orientation: ImageEditOrientation;
    exifRanges: readonly ImageEditRange[];
  };
};

function neutralBlob(file: File, orientation: ImageEditOrientation, ranges: readonly ImageEditRange[], mimeType: ImageEditMime): Blob {
  if (orientation === 1) return file;
  const parts: BlobPart[] = [];
  for (const [start, end] of imageEditDecodeRanges(file.size, ranges)) parts.push(file.slice(start, end));
  return new Blob(parts, { type: mimeType });
}

function drawTransformed(
  context: CanvasRenderingContext2D,
  bitmap: ImageBitmap,
  orientation: ImageEditOrientation,
  quarterTurns: ImageEditOptions["quarterTurns"],
  width: number,
  height: number,
): void {
  const step = imageEditOrientation(orientation);
  // EXIF orientation swaps the axes for 90°/270°; the user's rotation may swap them back.
  const orientationWidth = step.quarterTurns % 2 === 0 ? bitmap.width : bitmap.height;
  const orientationHeight = step.quarterTurns % 2 === 0 ? bitmap.height : bitmap.width;
  const userOdd = quarterTurns % 2 === 1;
  // The rounded target dimensions are authoritative, so each axis fills the canvas exactly.
  const scaleX = (userOdd ? height : width) / orientationWidth;
  const scaleY = (userOdd ? width : height) / orientationHeight;
  context.save();
  context.translate(width / 2, height / 2);
  // The user's rotation is outermost; the EXIF rotation and its mirror are innermost.
  context.rotate((quarterTurns * Math.PI) / 2);
  if (step.flip === "horizontal") context.scale(-1, 1);
  else if (step.flip === "vertical") context.scale(1, -1);
  context.scale(scaleX, scaleY);
  context.rotate((step.quarterTurns * Math.PI) / 2);
  context.drawImage(bitmap, -bitmap.width / 2, -bitmap.height / 2, bitmap.width, bitmap.height);
  context.restore();
}

function canvasContext(canvas: HTMLCanvasElement, opaque: boolean): CanvasRenderingContext2D {
  const context = canvas.getContext("2d", { alpha: !opaque });
  if (!context) throw new Error("当前浏览器无法编辑图片，请更新浏览器或使用普通上传");
  return context;
}

async function encodeCanvas(canvas: HTMLCanvasElement, mimeType: ImageEditMime, name: string): Promise<File> {
  const { promise, resolve } = Promise.withResolvers<Blob | null>();
  canvas.toBlob(resolve, mimeType, mimeType === "image/jpeg" ? IMAGE_EDIT_JPEG_QUALITY : undefined);
  const blob = await promise;
  if (!blob || !blob.size) throw new Error("图片编码失败");
  if (blob.type !== mimeType) throw new Error("图片编码格式不符");
  if (!matchesMediaHeader(mimeType, new Uint8Array(await blob.slice(0, 8).arrayBuffer()))) throw new Error("图片编码结果无法识别");
  return new File([blob], name, { type: mimeType });
}

async function prepareOne(file: File, options: ImageEditOptions): Promise<PreparedImageEdit> {
  const mimeType = imageEditMime(file.name);
  const header = await readImageEditHeader(
    file.size,
    async (offset, length) => new Uint8Array(await file.slice(offset, offset + length).arrayBuffer()),
    mimeType,
  );
  assertImageEditSourceSize(header.width, header.height);
  const source = { name: file.name, ...orientedImageEditSize(header), mimeType };
  const plan = planImageEdit(source, options);
  if (plan.changed) assertImageEditCanvasSize(plan.width, plan.height);

  const input = neutralBlob(file, header.orientation, header.exifRanges, mimeType);
  const bitmap = await createImageBitmap(input).catch(() => { throw new Error("无法解码图片"); });
  try {
    if (bitmap.width !== header.width || bitmap.height !== header.height) throw new Error("无法解码图片");
    if (!plan.changed) {
      return {
        file,
        plan,
        source,
        preview: {
          file,
          width: header.width,
          height: header.height,
          orientation: header.orientation,
          exifRanges: header.exifRanges,
        },
      };
    }

    const canvas = document.createElement("canvas");
    canvas.width = plan.width;
    canvas.height = plan.height;
    try {
      const context = canvasContext(canvas, plan.mimeType === "image/jpeg");
      if (plan.mimeType === "image/jpeg") {
        // JPEG has no alpha; compositing on white matches the preview's opaque background.
        context.fillStyle = "#fff";
        context.fillRect(0, 0, plan.width, plan.height);
      }
      drawTransformed(context, bitmap, header.orientation, options.quarterTurns, plan.width, plan.height);
      const output = await encodeCanvas(canvas, plan.mimeType, plan.name);
      return {
        file: output,
        plan,
        source,
        preview: { file: output, width: plan.width, height: plan.height, orientation: 1, exifRanges: [] },
      };
    } finally {
      canvas.width = 0;
      canvas.height = 0;
    }
  } finally {
    bitmap.close();
  }
}

let encoding: Promise<void> | undefined;

export async function prepareImageEditFiles(
  files: readonly File[],
  options: ImageEditOptions,
  isCurrent: () => boolean,
  onProgress: (done: number, total: number) => void,
): Promise<PreparedImageEdit[] | null> {
  const previous = encoding;
  const run = async () => {
    if (previous) await previous;
    return prepareImageEditBatch(
      files,
      async (file) => {
        try {
          return await prepareOne(file, options);
        } catch (error) {
          const message = error instanceof Error ? error.message : "无法处理图片";
          throw new Error(`${file.name}：${message}`);
        }
      },
      isCurrent,
      // Browser files are handles: dropping the array reference releases them.
      () => {},
      onProgress,
    );
  };
  const batch = run();
  const settled = batch.then(() => {}, () => {});
  encoding = settled;
  try {
    return await batch;
  } finally {
    if (encoding === settled) encoding = undefined;
  }
}

/** Decode only the current result into the visible canvas; no object URLs are created. */
export async function drawImageEditPreview(result: PreparedImageEdit, canvas: HTMLCanvasElement, isCurrent: () => boolean): Promise<boolean> {
  const { preview } = result;
  const oriented = preview.orientation >= 5 ? { width: preview.height, height: preview.width } : { width: preview.width, height: preview.height };
  const target = fitImageEditSize(oriented.width, oriented.height, IMAGE_EDIT_PREVIEW_SIDE);
  const input = neutralBlob(preview.file, preview.orientation, preview.exifRanges, result.plan.mimeType);
  const bitmap = await createImageBitmap(input).catch(() => { throw new Error("无法显示预览"); });
  try {
    if (!isCurrent()) return false;
    if (bitmap.width !== preview.width || bitmap.height !== preview.height) throw new Error("无法显示预览");
    canvas.width = target.width;
    canvas.height = target.height;
    const context = canvas.getContext("2d");
    if (!context) throw new Error("无法显示预览");
    drawTransformed(context, bitmap, preview.orientation, 0, target.width, target.height);
    return true;
  } finally {
    bitmap.close();
  }
}
