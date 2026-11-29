import test from 'node:test';
import assert from 'node:assert/strict';
import {
  clampChartWindow,
  clampYZoom,
  computePanWindow,
  computeZoomedPriceBounds,
  computeZoomWindow,
  resetChartWindow,
} from './chartViewport';

test('resetChartWindow anchors to the latest bars', () => {
  const win = resetChartWindow(180, 72);
  assert.equal(win.start, 108);
  assert.equal(win.count, 72);
  assert.equal(win.followLatest, true);

  const small = resetChartWindow(30, 72);
  assert.equal(small.start, 0);
  assert.equal(small.count, 30);
  assert.equal(small.followLatest, true);
});

test('computeZoomWindow zooms in around anchor and respects minBars', () => {
  const zoomedIn = computeZoomWindow(200, 100, 80, 0.75, 0.5, 12);
  assert.equal(zoomedIn.count, 60);
  assert.equal(zoomedIn.start, 110);

  const clampedMin = computeZoomWindow(200, 150, 14, 0.5, 0.5, 12);
  assert.equal(clampedMin.count, 12);
});

test('computeZoomWindow zooms out clamped to totalBars', () => {
  const zoomedOut = computeZoomWindow(120, 40, 80, 2.0, 0.5, 12);
  assert.equal(zoomedOut.count, 120);
  assert.equal(zoomedOut.start, 0);
  assert.equal(zoomedOut.followLatest, true);
});

test('computePanWindow pans left into history and clamps at edges', () => {
  const pannedLeft = computePanWindow(200, 120, 80, -30);
  assert.equal(pannedLeft.start, 90);
  assert.equal(pannedLeft.count, 80);
  assert.equal(pannedLeft.followLatest, false);

  const pannedPastStart = computePanWindow(200, 10, 80, -50);
  assert.equal(pannedPastStart.start, 0);
  assert.equal(pannedPastStart.followLatest, false);

  const pannedToEnd = computePanWindow(200, 100, 80, 40);
  assert.equal(pannedToEnd.start, 120);
  assert.equal(pannedToEnd.followLatest, true);
});

test('clampChartWindow handles empty candle arrays cleanly', () => {
  const empty = clampChartWindow(0, 5, 50);
  assert.deepEqual(empty, { start: 0, count: 0, followLatest: true });
});

test('computeZoomedPriceBounds zooms vertically and shifts with yOffset', () => {
  const base = { min: 100, max: 200 };
  const zoomedIn = computeZoomedPriceBounds(base, 2.0, 0);
  assert.equal(zoomedIn.min, 125);
  assert.equal(zoomedIn.max, 175);

  const zoomedOut = computeZoomedPriceBounds(base, 0.5, 0);
  assert.equal(zoomedOut.min, 50);
  assert.equal(zoomedOut.max, 250);

  const pannedUp = computeZoomedPriceBounds(base, 2.0, 20);
  assert.equal(pannedUp.min, 145);
  assert.equal(pannedUp.max, 195);

  assert.equal(clampYZoom(10), 6);
  assert.equal(clampYZoom(0.05), 0.25);
});

