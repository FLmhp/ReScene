import { describe, expect, it } from "vitest";
import {
  assertImageEditCanvasSize, assertImageEditSourceSize, DEFAULT_IMAGE_EDIT, imageEditDecodeRanges,
  imageEditOrientation, orientedImageEditSize, planImageEdit, prepareImageEditBatch, readImageEditHeader,
} from "./image-edit";
import type { ImageEditOrientation, ImageEditSource } from "./image-edit";

const source: ImageEditSource = { name: "a.b.JPEG", width: 2400, height: 1600, mimeType: "image/jpeg" };

describe("planImageEdit", () => {
  it("rounds a rotated image to its selected longest edge", () => {
    expect(planImageEdit(source, { quarterTurns: 1, maxSide: 1600, format: "png" })).toEqual({
      name: "a.b-edited.png", width: 1067, height: 1600, mimeType: "image/png", changed: true,
    });
  });

  it("keeps subpixel short sides at least one pixel", () => {
    expect(planImageEdit({ ...source, width: 1, height: 8192 }, { ...DEFAULT_IMAGE_EDIT, maxSide: 1600 })).toMatchObject({
      width: 1, height: 1600, changed: true, name: "a.b-edited.jpg",
    });
  });

  it("does not upscale or rename an input already in the requested format", () => {
    expect(planImageEdit(source, { ...DEFAULT_IMAGE_EDIT, maxSide: 3200, format: "jpeg" })).toEqual({ ...source, changed: false });
  });

  it("re-encodes a square even when rotation does not change the dimensions", () => {
    expect(planImageEdit({ ...source, width: 1600 }, { ...DEFAULT_IMAGE_EDIT, quarterTurns: 2 })).toMatchObject({
      name: "a.b-edited.jpg", width: 1600, height: 1600, changed: true,
    });
  });

  it("rejects a source or canvas just beyond its corresponding limit", () => {
    assertImageEditSourceSize(6000, 4000);
    assertImageEditSourceSize(8192, 1);
    assertImageEditCanvasSize(4096, 4096);
    expect(() => assertImageEditSourceSize(6000, 4001)).toThrow("普通上传");
    expect(() => assertImageEditSourceSize(8193, 1)).toThrow("普通上传");
    expect(() => assertImageEditCanvasSize(1, 4097)).toThrow("较短的最长边");
  });
});

function tiff(value: number, little: boolean) {
  const data = new DataView(new ArrayBuffer(26));
  data.setUint16(0, little ? 0x4949 : 0x4d4d);
  data.setUint16(2, 42, little);
  data.setUint32(4, 8, little);
  data.setUint16(8, 1, little);
  data.setUint16(10, 0x0112, little);
  data.setUint16(12, 3, little);
  data.setUint32(14, 1, little);
  data.setUint16(18, value, little);
  return new Uint8Array(data.buffer);
}

function app1(exif: Uint8Array) {
  return [255, 225, 0, 8 + exif.length, 69, 120, 105, 102, 0, 0, ...exif];
}

const frameAndScan = [
  255, 192, 0, 11, 8, 0, 20, 0, 30, 1, 1, 0x11, 0,
  255, 218, 0, 8, 1, 1, 0, 0, 63, 0, 1, 255, 217,
];

function jpeg(...segments: number[][]) {
  return Uint8Array.of(255, 216, ...segments.flat(), ...frameAndScan);
}

function chunk(tag: string, bytes: Uint8Array) {
  const result = new Uint8Array(12 + bytes.length);
  new DataView(result.buffer).setUint32(0, bytes.length);
  result.set(Array.from(tag, (char) => char.charCodeAt(0)), 4);
  result.set(bytes, 8);
  return result;
}

const pngHead = Uint8Array.of(137, 80, 78, 71, 13, 10, 26, 10,
  ...chunk("IHDR", Uint8Array.of(0, 0, 0, 30, 0, 0, 0, 20, 8, 6, 0, 0, 0)));
const pngEnd = chunk("IEND", new Uint8Array());

function readHeader(bytes: Uint8Array) {
  return readImageEditHeader(bytes.length, async (offset, length) => bytes.subarray(offset, offset + length));
}

describe("image edit headers", () => {
  it.each([
    [1, 0, null], [2, 0, "horizontal"], [3, 2, null], [4, 0, "vertical"],
    [5, 1, "horizontal"], [6, 1, null], [7, 1, "vertical"], [8, 3, null],
  ] as const)("uses EXIF %d to determine source dimensions and exact rotation and flip order", async (value, quarterTurns, flip) => {
    const segment = app1(tiff(value, value % 2 === 0));
    const header = await readHeader(jpeg(segment));
    expect(header).toEqual({ width: 30, height: 20, orientation: value, exifRanges: [[2, 2 + segment.length]] });
    expect(orientedImageEditSize(header)).toEqual(value >= 5 ? { width: 20, height: 30 } : { width: 30, height: 20 });
    expect(imageEditOrientation(value satisfies ImageEditOrientation)).toEqual({ quarterTurns, flip });
  });

  it("ignores invalid TIFF offsets and invalid values but removes all EXIF segments before decoding", async () => {
    const malformed = tiff(7, true);
    new DataView(malformed.buffer).setUint32(4, 0xffffffff, true);
    const invalid = app1(malformed);
    const outOfRange = app1(tiff(9, false));
    const valid = app1(tiff(5, true));
    expect((await readHeader(jpeg(invalid, outOfRange))).orientation).toBe(1);
    const bytes = jpeg(invalid, outOfRange, valid);
    const header = await readHeader(bytes);
    expect(header.orientation).toBe(5);
    const neutral = [...imageEditDecodeRanges(bytes.length, header.exifRanges)].flatMap(([start, end]) => [...bytes.subarray(start, end)]);
    expect(Uint8Array.from(neutral)).toEqual(jpeg());
  });

  it("reads PNG EXIF after IDAT without reading the compressed pixels", async () => {
    const pixels = chunk("IDAT", new Uint8Array(2048));
    const exif = chunk("eXIf", tiff(7, false));
    const bytes = Uint8Array.of(...pngHead, ...pixels, ...exif, ...pngEnd);
    const dataStart = pngHead.length + 8;
    const exifStart = pngHead.length + pixels.length;
    const header = await readImageEditHeader(bytes.length, async (offset, length) => {
      expect(offset + length <= dataStart || offset >= exifStart).toBe(true);
      return bytes.subarray(offset, offset + length);
    });
    expect(header).toEqual({ width: 30, height: 20, orientation: 7, exifRanges: [[exifStart, exifStart + exif.length]] });
  });

  it("rejects truncation, oversized JPEG segments and PNG chunks, missing dimensions and short reader results", async () => {
    const png = Uint8Array.of(...pngHead, ...chunk("eXIf", tiff(5, true)), ...pngEnd);
    for (const bytes of [
      jpeg().subarray(0, 10), jpeg([255, 225, 255, 255]), Uint8Array.of(255, 216, ...frameAndScan.slice(13)),
      png.subarray(0, png.length - 1), Uint8Array.of(...pngHead, 255, 255, 255, 255, 73, 68, 65, 84),
    ]) {
      await expect(readHeader(bytes)).rejects.toThrow("无法解码图片");
    }
    await expect(readImageEditHeader(64, async () => new Uint8Array(2))).rejects.toThrow("无法解码图片");
    await expect(readImageEditHeader(png.length, async (offset, length) => png.subarray(offset, offset + length), "image/jpeg"))
      .rejects.toThrow("内容与扩展名不符");
  });

  it("enforces the 4096-entry boundary in both containers", async () => {
    const markers = (count: number) => new Array<number>(2 * count).fill(0).map((_, i) => i % 2 ? 1 : 255);
    const emptyChunk = chunk("tEXt", new Uint8Array());
    const chunks = (count: number) => Array.from({ length: count }, () => [...emptyChunk]).flat();
    expect((await readHeader(jpeg(markers(4094)))).width).toBe(30);
    await expect(readHeader(jpeg(markers(4095)))).rejects.toThrow("无法解码图片");
    expect((await readHeader(Uint8Array.of(...pngHead, ...chunks(4094), ...pngEnd))).width).toBe(30);
    await expect(readHeader(Uint8Array.of(...pngHead, ...chunks(4095), ...pngEnd))).rejects.toThrow("无法解码图片");
  });
});

describe("prepareImageEditBatch", () => {
  it("prepares in order and hands off the generated results only when finished", async () => {
    const progress: number[][] = [];
    const released: string[] = [];
    const results = await prepareImageEditBatch(
      [1, 2], async (file) => `edited-${file}`, () => true,
      (file) => { released.push(file); }, (done, total) => { progress.push([done, total]); },
    );
    expect(results).toEqual(["edited-1", "edited-2"]);
    expect(progress).toEqual([[0, 2], [1, 2], [2, 2]]);
    expect(released).toEqual([]);
  });

  it("does not start decoding if cancelled before the first item", async () => {
    const cancelled = await prepareImageEditBatch(
      [1], async () => { throw new Error("unexpected decode"); }, () => false,
      () => {}, () => {},
    );
    expect(cancelled).toBeNull();
  });

  it("releases completed and late files on cancellation and does not start the next item", async () => {
    const started: number[] = [];
    const released: string[] = [];
    let current = true;
    const late = Promise.withResolvers<string>();
    const encoding = Promise.withResolvers<void>();
    const batch = prepareImageEditBatch(
      [1, 2, 3], async (file) => {
        started.push(file);
        if (file !== 2) return `edited-${file}`;
        encoding.resolve();
        return late.promise;
      },
      () => current, (file) => { released.push(file); }, () => {},
    );
    await encoding.promise;
    current = false;
    late.resolve("edited-2");
    expect(await batch).toBeNull();
    expect(started).toEqual([1, 2]);
    expect(released).toEqual(["edited-1", "edited-2"]);
  });

  it("cleans up the whole prepared prefix and preserves the original encoding failure", async () => {
    const failure = new Error("corrupt input");
    const released: number[] = [];
    await expect(prepareImageEditBatch(
      [1, 2, 3], async (file) => { if (file === 3) throw failure; return file; }, () => true,
      (file) => { released.push(file); if (file === 1) throw new Error("cleanup failed"); }, () => {},
    )).rejects.toBe(failure);
    expect(released).toEqual([1, 2]);
  });
});
