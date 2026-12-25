import assert from 'node:assert/strict';
import test from 'node:test';

import { isLong } from './clamp.ts';

// A line of the results page's text: 16px at line-height 1.7. Heights arrive rounded to whole pixels.
const LINE = 27.2;
const tall = (lines: number) => Math.round(lines * LINE);

test('text that fits the lines shown is not long', () => {
  for (const lines of [1, 2, 3, 4]) assert.equal(isLong(tall(lines), LINE, 4), false, `${lines} lines`);
});

test('text one line over is shown whole: opening it would reveal a single line', () => {
  assert.equal(isLong(tall(5), LINE, 4), false);
  assert.equal(isLong(tall(7), LINE, 6), false);
});

test('text two or more lines over is long', () => {
  for (const lines of [6, 7, 12, 40]) assert.equal(isLong(tall(lines), LINE, 4), true, `${lines} lines`);
  assert.equal(isLong(tall(8), LINE, 6), true);
});

test('the same text can be long on a phone and not on a desktop', () => {
  // About 420 characters: 5 lines at a desktop card's width, 12 at a phone's.
  assert.equal(isLong(tall(5), LINE, 4), false);
  assert.equal(isLong(tall(12), LINE, 6), true);
});

test('a measurement that cannot be read never hides text', () => {
  assert.equal(isLong(tall(40), Number.NaN, 4), false);     // line-height: normal
  assert.equal(isLong(tall(40), 0, 4), false);
  assert.equal(isLong(tall(40), LINE, Number.NaN), false);  // no line count in the stylesheet
  assert.equal(isLong(tall(40), LINE, 0), false);
  assert.equal(isLong(0, LINE, 4), false);                  // not laid out yet
  assert.equal(isLong(Number.NaN, LINE, 4), false);
});
