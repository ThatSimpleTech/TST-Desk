// Whether a modal is open over the app (APPROVE-01, audit).
//
// A modal covers the approval bar, so a card could wait unseen behind
// Settings or the command palette. Every modal in the app marks itself
// with aria-modal="true"; this watches the document for one.

export const modal = $state({ open: false });

let observer: MutationObserver | null = null;

function check(root: ParentNode): void {
	modal.open = root.querySelector('[aria-modal="true"]') !== null;
}

/** Start watching. Returns a stop function; safe to call more than once. */
export function watchModals(root: HTMLElement = document.body): () => void {
	observer?.disconnect();
	check(root);
	observer = new MutationObserver(() => check(root));
	observer.observe(root, {
		childList: true,
		subtree: true,
		attributes: true,
		attributeFilter: ["aria-modal"],
	});
	return () => {
		observer?.disconnect();
		observer = null;
		modal.open = false;
	};
}
