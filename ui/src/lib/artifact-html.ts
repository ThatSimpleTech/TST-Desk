// Interactive HTML artifact preview wrapper.
//
// Artifacts run inside an origin-isolated `srcdoc` iframe
// (`sandbox="allow-scripts allow-forms allow-popups"`, without
// `allow-same-origin`) with a first-wins CSP (`connect-src 'none'`,
// `default-src 'none'`, inline scripts/styles and data:/blob: media allowed).
// Inline `<script>`, `<style>`, `<form>`, `data-*`, `#anchor` links, Canvas,
// and SVG all work; only `<meta http-equiv="refresh">` and `<base>` tags are
// stripped to prevent surprise navigation.

import { htmlPreviewSrcdoc } from "./artifacts";

/** Shown above an HTML preview. */
export const STATIC_PREVIEW_NOTE = "Closed-off interactive preview. Network access is disabled.";

const META_REFRESH_RE = /<meta\b[^>]*http-equiv\s*=\s*["']?refresh["']?[^>]*>/gi;
const BASE_TAG_RE = /<base\b[^>]*>/gi;

/** Strip `<meta http-equiv="refresh">` and `<base>` while keeping interactive
 *  HTML (`<script>`, `<style>`, `<form>`, `data-*`, `#anchor`, Canvas, SVG). */
export function sanitizeArtifactHtml(html: string): string {
	return html.replace(META_REFRESH_RE, "").replace(BASE_TAG_RE, "");
}

/** The `srcdoc` an HTML artifact is shown with: strips meta-refresh/base and
 *  injects the first-wins network-blocking CSP. */
export function artifactPreviewSrcdoc(html: string): string {
	return htmlPreviewSrcdoc(sanitizeArtifactHtml(html));
}
