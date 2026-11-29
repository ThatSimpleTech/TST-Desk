// Reactive props for mounting Markdown in a test, so a test can stream text
// into a mounted message and end the stream (CHAT-01 review).
export function markdownProps(text: string, live: boolean): { text: string; live: boolean } {
	const props = $state({ text, live });
	return props;
}
