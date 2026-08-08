import { test, describe } from 'node:test';
import assert from 'node:assert/strict';
import { checkExpressionBalance, extractInterpolations } from '../tools/validate.mjs';

describe('extractInterpolations', () => {
  test('pulls a simple interpolation', () => {
    assert.deepEqual(extractInterpolations('a @{utcNow()} b'), ['utcNow()']);
  });

  test('does not stop at a brace inside a string literal', () => {
    // This is the regression that mattered: these expressions build JSON payloads, so their
    // literals are full of braces. A non-greedy regex truncates here and reports a valid
    // expression as an unterminated string.
    const s = "@{concat('{\"client\":{\"name\":\"', items('x')?['Title'], '\"}}')}";
    const [expr] = extractInterpolations(s);
    assert.ok(expr.endsWith("')"), `truncated: ${expr}`);
    assert.equal(checkExpressionBalance(expr), null);
  });

  test('handles several interpolations in one string', () => {
    const got = extractInterpolations('@{a()} middle @{b()}');
    assert.deepEqual(got, ['a()', 'b()']);
  });

  test('reports a genuinely unclosed interpolation rather than silently dropping it', () => {
    const [expr] = extractInterpolations('@{concat(');
    assert.ok(checkExpressionBalance(expr), 'an unclosed expression must be flagged');
  });

  test('ignores the @@ escape', () => {
    assert.deepEqual(extractInterpolations('@@{notAnExpression}'), []);
  });
});

describe('checkExpressionBalance', () => {
  test('accepts balanced expressions', () => {
    assert.equal(checkExpressionBalance("coalesce(body('x')?['a'], 0)"), null);
    assert.equal(checkExpressionBalance("if(equals(a(), 'b'), c(), d())"), null);
  });

  test('catches the real bug it was written for', () => {
    // Shipped in bot18: a ']' closing a '(' — PA reports this as "flow could not be saved".
    const bad = "contains(string(take(outputs('Compose_archive'), 6)), body('Parse_the_post')?['angle']]";
    assert.match(checkExpressionBalance(bad), /mismatched|unbalanced/);
  });

  test('catches unclosed parens and stray closers', () => {
    assert.match(checkExpressionBalance('concat(a(), b('), /unbalanced/);
    assert.match(checkExpressionBalance('concat(a()))'), /stray/);
  });

  test('treats a doubled single quote as an escaped quote, not a terminator', () => {
    assert.equal(checkExpressionBalance("concat('it''s fine', a())"), null);
  });

  test('catches an unterminated literal', () => {
    assert.equal(checkExpressionBalance("concat('oops"), 'unterminated string literal');
  });

  test('ignores delimiters inside string literals', () => {
    assert.equal(checkExpressionBalance("concat('([{', a())"), null);
  });
});
