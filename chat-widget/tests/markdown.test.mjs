// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (chat-widget/tests/markdown.test.mjs)
//   Purpose   : Verifies the Markdown sanitizer against HTML/script injection, unsafe links and
//               rendering features.
//   Data flow : tests for DF-2 (XSS)
//   Input     : dist/markdown.mjs
//   Output    : assertions
//   Used by   : node --test
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
import { test } from "node:test";
import assert from "node:assert/strict";
import { renderMarkdown } from "../dist/markdown.mjs";

test("escapes raw HTML and script injection", () => {
  const html = renderMarkdown('<img src=x onerror=alert(1)><script>alert(1)</script> **bold**');
  assert.ok(!html.includes("<img"));
  assert.ok(!html.includes("<script"));
  assert.ok(html.includes("&lt;script&gt;"));
  assert.ok(html.includes("<strong>bold</strong>"));
});

test("blocks javascript: and protocol-relative links", () => {
  assert.ok(!renderMarkdown("[x](javascript:alert(1))").includes("href"));
  assert.ok(!renderMarkdown("[x](//evil.example)").includes("href"));
  assert.ok(renderMarkdown("[ok](https://example.com)").includes('href="https://example.com"'));
  assert.ok(renderMarkdown("[r](/ai/reports/1)").includes('href="/ai/reports/1"'));
});

test("attribute breakout in link is impossible", () => {
  const html = renderMarkdown('[x](https://a.com/"onmouseover="alert(1))');
  assert.ok(!html.includes('"onmouseover="'));
});

test("table rows without a separator (streaming) terminate and stay escaped", () => {
  // Regression: these inputs used to loop forever (the tab crashed while a table streamed in).
  for (const md of ["| Field |", "| Field | ", "### Title\n\n| Field |", "| a | b |\n| 1 | 2 |", "text\n| a |\nmore"]) {
    const html = renderMarkdown(md);
    assert.ok(html.length < 1000, `unexpected output size for ${JSON.stringify(md)}`);
    assert.ok(html.includes("|"), "row text is kept as a paragraph");
  }
  assert.ok(!renderMarkdown("| <script>x</script> |").includes("<script"));
  // Every prefix of a streamed table must render (simulates message_delta updates).
  const full = "### Live CMS data\n\n**Incident Statistics**\n\n| Field | Value |\n|---|---|\n| total | 12 |\n";
  for (let n = 0; n <= full.length; n++) renderMarkdown(full.slice(0, n));
  assert.ok(renderMarkdown(full).includes("<table>"));
});

test("renders tables, lists, code and citations", () => {
  const md = "| a | b |\n|---|---|\n| 1 | <b>2</b> |\n\n1. one\n2. two\n\n```\n<x>\n```\nSee [S1].";
  const html = renderMarkdown(md);
  assert.ok(html.includes("<table>") && html.includes("<td>&lt;b&gt;2&lt;/b&gt;</td>"));
  assert.ok(html.includes("<ol><li>one</li><li>two</li></ol>"));
  assert.ok(html.includes("<pre><code>&lt;x&gt;</code></pre>"));
  assert.ok(html.includes('class="cite" data-ref="S1"'));
});
