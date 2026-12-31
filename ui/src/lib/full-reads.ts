// What the cost popover says of text the provider read again at full price (TD-5588).

import { formatUsd } from './cost-format.js';
import type { FullRead, FullReadReason } from './protocol';

const REASONS: Record<FullReadReason, string> = {
	model: 'another model went on',
	level: 'the thinking level changed',
	tools: 'the tools changed',
	instructions: 'the instructions or the file list changed',
	summary: 'older steps were summed up',
	picture: 'an older picture changed',
	result: 'an older result changed',
	message: 'an older message changed',
	pause: 'pause over 5 minutes',
	forgotten: 'the provider had forgotten it',
};

/** One line for all the reasons, in the order they come: the dearest first. Empty when nothing
 *  was read again. A model without prices has no dollars to name, so the line names tokens. */
export function fullReadsLine(reads: readonly FullRead[]): string {
	if (reads.length === 0) return '';
	const sum = (of: (read: FullRead) => number): number => reads.reduce((n, read) => n + of(read), 0);
	const times = sum((read) => read.times);
	const cost = sum((read) => read.extra_cost);
	const dollars = cost >= 0.01 ? `$${cost.toFixed(2)}` : formatUsd(cost);
	const what =
		cost > 0
			? `at full price ${count(times)}, ${dollars} more`
			: `in full ${count(times)}, ${sum((read) => read.tokens).toLocaleString('en-US')} tokens`;
	// A newer engine may know a reason that this window does not.
	const why = reads.map((read) => `${REASONS[read.reason] ?? 'another reason'} (${read.times})`);
	return `Read again ${what}: ${why.join(', ')}.`;
}

function count(times: number): string {
	return times === 1 ? 'once' : `${times} times`;
}
