// Minimal allowlist HTML sanitizer for the agent chat panel.
//
// The chat renders markdown from agent-authored `say`/`status` events, and
// the session journal is writable by anything with /data access — so that
// text is untrusted and marked's HTML output must be neutralized before it
// reaches innerHTML. This is NOT a general-purpose sanitizer: it is a tight
// allowlist tuned for chat markdown on a loopback, single-user UI. It parses
// into an inert document, drops every tag/attribute not on the allowlist, and
// blocks non-http(s)/mailto link targets — closing the realistic vectors
// (`<img onerror>`, `<script>`, `javascript:` hrefs, inline event handlers).

const ALLOWED_TAGS = new Set([
  "A", "P", "BR", "HR", "EM", "STRONG", "B", "I", "DEL", "CODE", "PRE",
  "BLOCKQUOTE", "UL", "OL", "LI", "SPAN", "H1", "H2", "H3", "H4", "H5", "H6",
]);
const SAFE_HREF = /^(https?:|mailto:)/i;

function scrub(node) {
  // Post-order: sanitize descendants first so unwrapping a disallowed element
  // promotes already-clean children.
  for (const child of [...node.childNodes]) {
    if (child.nodeType === 3) continue; // text is safe
    if (child.nodeType !== 1) { child.remove(); continue; } // comments, etc.
    scrub(child);
    if (!ALLOWED_TAGS.has(child.tagName)) {
      child.replaceWith(...child.childNodes);
      continue;
    }
    for (const attr of [...child.attributes]) {
      const keep =
        child.tagName === "A" &&
        attr.name.toLowerCase() === "href" &&
        SAFE_HREF.test(attr.value.trim());
      if (!keep) child.removeAttribute(attr.name);
    }
    if (child.tagName === "A" && child.hasAttribute("href")) {
      child.setAttribute("target", "_blank");
      child.setAttribute("rel", "noreferrer");
    }
  }
}

export function sanitizeHtml(dirty) {
  const doc = new DOMParser().parseFromString(String(dirty), "text/html");
  scrub(doc.body);
  return doc.body.innerHTML;
}
