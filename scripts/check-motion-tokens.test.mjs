import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";
import ts from "typescript";

const load = file => {
  const source = readFileSync(new URL(`../packages/design-tokens/src/${file}`, import.meta.url), "utf8");
  const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
  const exports = {};
  runInNewContext(`(function(exports){${compiled}\n})(exports)`, { exports, RangeError });
  return exports;
};
const motion = load("motion.ts");
const tokens = load("tokens.ts");

const ratio = (a, b) => {
  const luminance = color => {
    const c = [1, 3, 5].map(i => parseInt(color.slice(i, i + 2), 16) / 255).map(x => x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4);
    return c[0] * 0.2126 + c[1] * 0.7152 + c[2] * 0.0722;
  };
  const x = luminance(a), y = luminance(b);
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
};

test("momentum projection follows exponential decay and keeps direction", () => {
  assert.ok(Math.abs(motion.projectMomentum(1000) - 499) < 0.5);
  assert.equal(motion.projectMomentum(0), 0);
  assert.ok(Math.abs(motion.projectMomentum(-1000) + 499) < 0.5);
  assert.ok(Math.abs(motion.projectMomentum(1000, motion.DECELERATION.fast)) < Math.abs(motion.projectMomentum(1000)));
});

test("rubber-banding is symmetric, monotonic, and bounded by the dimension", () => {
  assert.equal(motion.rubberband(0, 400), 0);
  assert.equal(motion.rubberband(-50, 400), -motion.rubberband(50, 400));
  let previous = 0;
  for (let overshoot = 1; overshoot <= 5000; overshoot += 1) {
    const value = motion.rubberband(overshoot, 400);
    assert.ok(Math.abs(value) < 400, `overshoot ${overshoot} escaped the bound`);
    assert.ok(value > previous, `overshoot ${overshoot} is not increasing`);
    previous = value;
  }
});

test("snapping picks the nearest point and rejects an empty set", () => {
  assert.equal(motion.nearestSnap([0, 300, 600], 449), 300);
  assert.equal(motion.nearestSnap([0, 300, 600], 451), 600);
  assert.equal(motion.nearestSnap([0, 300, 600], -800), 0);
  assert.throws(() => motion.nearestSnap([], 1), RangeError);
});

test("spring adapters translate damping ratio and response", () => {
  const sheet = motion.toMotionSpring(motion.SPRING.sheet);
  assert.ok(Math.abs(sheet.bounce - 0.2) < 1e-9);
  assert.equal(sheet.visualDuration, 0.3);
  assert.deepEqual({ ...motion.toReanimatedSpring(motion.SPRING.settle) }, { dampingRatio: 1, duration: 400 });
});

test("danger text stays legible on panels and backgrounds", () => {
  for (const colorway of ["jade", "ultramarine", "ink"]) {
    for (const dark of [false, true]) {
      const palette = tokens.resolvePalette(colorway, dark);
      for (const surface of ["panel", "bg"]) {
        const value = ratio(palette.danger, palette[surface]);
        assert.ok(value >= 4.5, `${colorway}/${dark ? "dark" : "light"} danger on ${surface} is ${value.toFixed(2)}`);
      }
    }
  }
});
