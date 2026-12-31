<script lang="ts">
	// Sanitized markdown rendering (TD-1004). What LiveMarkdown draws is
	// DOMPurify-clean, and goes into the message's own shadow root (CHAT-01),
	// so nothing in it can match or style the app. Copy buttons inside code
	// blocks are wired by one delegated click handler inside that root;
	// feedback is written to the clicked button directly since the markup is
	// generated.
	import { LiveMarkdown } from "../../markdown-live";
	import { openExternal } from '../../external-link';
	import { session } from "../../session-status.svelte.js";
	import { reachable } from "../../space-server";
	import { hydrateMermaid } from "../../markdown-mermaid";
	// The hljs theme (TD-1609) and the message styles are adopted by the
	// shadow root (message-root.ts), not the document.
	import { attachMessageRoot } from "../../message-root";
	import { markShortCells } from "../../message-tables";
	import { tick } from "svelte";
	import LinkMenu from "./LinkMenu.svelte";
	import { look } from "../../looks/store.svelte.js";
	import { closeLinkMenu, linkMenu, openLinkMenu } from "../../link-menu.svelte";

	let { text, live = false }: { text: string; live?: boolean } = $props();

	let host: HTMLDivElement | undefined = $state();
	let root: HTMLDivElement | undefined = $state();
	let drawing: LiveMarkdown | undefined;

	$effect(() => {
		const el = host;
		if (el === undefined || root !== undefined) return;
		const body = attachMessageRoot(el);
		body.addEventListener("click", handleClick);
		body.addEventListener("contextmenu", handleContextMenu);
		drawing = new LiveMarkdown(body);
		root = body;
	});

	$effect(() => {
		if (root === undefined) return;
		if (live) drawing?.write(text);
		else drawing?.finish(text);
	});

	// Only Modern's rules use the marks, and only a finished message gets them:
	// a redraw compares the markup and would find them in it.
	$effect(() => {
		void text;
		if (!live && root !== undefined && look.current === "modern") markShortCells(root);
	});

	$effect(() => () => drawing?.stop());

	$effect(() => {
		const source = text;
		const streaming = live;
		const el = root;
		if (streaming || el === undefined) return;
		void tick().then(async () => {
			if (root !== el || source !== text) return;
			if (el.querySelector(".md-katex-ph") !== null) {
				const { hydrateKatex } = await import("../../markdown-katex");
				hydrateKatex(el);
			}
			if (el.querySelector(".md-mermaid") !== null) {
				await hydrateMermaid(el);
			}
		});
	});

	async function openLink(url: string): Promise<void> {
		await openExternal(await reachable(session.sessionId, url));
	}

	// A right-click on a link gets the app's own menu, not the engine's
	// (TD-5409, PKGUI-01): its "Download Linked File" fetched the URL itself
	// and wrote the file somewhere unseen.
	const me = Symbol("message");

	function handleContextMenu(event: MouseEvent): void {
		const anchor = (event.target as HTMLElement).closest<HTMLElement>("a[href]");
		if (anchor === null) return;
		event.preventDefault();
		const href = anchor.getAttribute("href");
		if (href !== null) openLinkMenu(me, href, anchor, event);
	}

	function copyLink(url: string): void {
		void navigator.clipboard.writeText(url).catch(() => undefined);
	}

	function handleClick(event: MouseEvent): void {
		// Model-emitted links open in the OS browser via the opener plugin —
		// the webview itself never navigates (TD-4806). The renderer already
		// rewrote the anchor's target/rel as defense in depth.
		const anchor = (event.target as HTMLElement).closest("a[href]");
		if (anchor !== null) {
			event.preventDefault();
			const href = anchor.getAttribute("href");
			if (href !== null) void openLink(href);
			return;
		}
		const btn = (event.target as HTMLElement).closest("[data-copy-btn]");
		if (btn === null) return;
		const code = btn.closest(".code-block")?.querySelector("code");
		navigator.clipboard
			.writeText(code?.textContent ?? "")
			.then(() => {
				btn.textContent = "Copied!";
				setTimeout(() => {
					btn.textContent = "Copy";
				}, 1500);
			})
			.catch(() => {
				btn.textContent = "Copy failed";
				setTimeout(() => {
					btn.textContent = "Copy";
				}, 1500);
			});
	}
</script>

<!-- The message renders in this host's shadow root (CHAT-01). Clicks on its
     generated links and copy buttons are handled inside that root. The look is
     repeated on the host, where looks/message.css can see it (TD-5567). -->
<div class="markdown-host" data-part="message-body" data-look={look.current} bind:this={host}></div>
{#if linkMenu.owner === me}
	<LinkMenu
		url={linkMenu.url}
		x={linkMenu.x}
		y={linkMenu.y}
		onopen={(url) => void openLink(url)}
		oncopy={copyLink}
		onclose={() => closeLinkMenu()}
	/>
{/if}
