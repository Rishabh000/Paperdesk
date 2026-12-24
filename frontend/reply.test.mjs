import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { Reply } from "./reply.mjs";

const render = (text) => renderToStaticMarkup(React.createElement(Reply, { text }));

test("quote, metrics and disclosure render with inline or multiline bullets", () => {
  for (const gap of ["  ", "\n"]) {
    const html = render(["NVLX **$142.35**", "* **Previous Close:** $139.80",
      "* **Volume:** 18,450,000", "", "*Note: All data is synthetic.*"].join(gap));
    assert.match(html, /<strong>\$142.35<\/strong>/);
    assert.equal(html.match(/<li>/g).length, 2);
    assert.match(html, /<em>Note: All data is synthetic.<\/em>/);
  }
});

test("model text cannot embed HTML, links or tracking pixels", () => {
  const html = render('<img src="x"> ![img](https://example.org) [NVLX](javascript:alert)');
  assert.doesNotMatch(html, /<img|<a |javascript:/);
  assert.match(html, /NVLX/);
});
