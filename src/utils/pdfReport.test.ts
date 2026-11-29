import test from 'node:test';
import assert from 'node:assert/strict';
import { buildEquityDiagramGeometry, formatPdfINR } from './pdfReport';

test('formatPdfINR formats ASCII Rupee amounts cleanly without Unicode font issues', () => {
  assert.equal(formatPdfINR(2500, true), '+Rs. 2,500');
  assert.equal(formatPdfINR(-1395, true), '-Rs. 1,395');
  assert.equal(formatPdfINR(0, true), 'Rs. 0');
  assert.equal(formatPdfINR(105.5, false, true), 'Rs. 105.50');
});

test('buildEquityDiagramGeometry scales equity line and drawdown bars within plot bounds', () => {
  const geom = buildEquityDiagramGeometry(
    [
      { label: '2026-11-25', equity: 1500, drawdown: 0 },
      { label: '2026-11-26', equity: 200, drawdown: -1300 },
      { label: '2026-11-27', equity: 2600, drawdown: 0 },
    ],
    24,
    10,
    150,
    50
  );

  assert.equal(geom.equityCoords.length, 3);
  assert.equal(geom.drawdownBars.length, 1);
  assert.ok(geom.equityCoords[2].y < geom.equityCoords[1].y);
  assert.ok(geom.drawdownBars[0].h > 0);
  assert.ok(geom.zeroY >= 10 && geom.zeroY <= 60);
});
