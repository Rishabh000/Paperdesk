import React from "react";
import Markdown from "react-markdown";

// Some providers put several "* **Label:** value" bullets on one line.
function formatLists(text) {
  return text.split("\n").map((line) => {
    if (!/\S[ \t]+\* +\*\*[^*]+:\*\*/.test(line)) return line;
    return line.replace(/[ \t]+\* +(?=\*\*[^*]+:\*\*)/g, "\n* ")
      .replace(/[ \t]+(?=\*Note:)/i, "\n\n");
  }).join("\n");
}

export const Reply = React.memo(function Reply({ text }) {
  return React.createElement(Markdown, {
    skipHtml: true,
    disallowedElements: ["img", "a"],
    unwrapDisallowed: true,
  }, formatLists(text));
});
