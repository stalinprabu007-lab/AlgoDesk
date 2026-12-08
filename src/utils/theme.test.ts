import test from 'node:test';
import assert from 'node:assert/strict';
import { nextThemeMode, normalizeThemeMode } from './theme';

test('normalizeThemeMode defaults to dark and recognizes light mode', () => {
  assert.equal(normalizeThemeMode(undefined), 'dark');
  assert.equal(normalizeThemeMode(null), 'dark');
  assert.equal(normalizeThemeMode('dark'), 'dark');
  assert.equal(normalizeThemeMode('light'), 'light');
  assert.equal(normalizeThemeMode('invalid'), 'dark');
});

test('nextThemeMode toggles cleanly between dark and light', () => {
  assert.equal(nextThemeMode('dark'), 'light');
  assert.equal(nextThemeMode('light'), 'dark');
});
