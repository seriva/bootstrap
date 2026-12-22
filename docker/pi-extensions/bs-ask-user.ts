/**
 * Bootstrap Ask User extension for Pi (`~/.pi/agent/extensions/bs-ask-user.ts`).
 *
 * Exposes a structured `ask_user` tool backed by Pi's built-in dialog methods
 * (`ctx.ui.select` and `ctx.ui.input`), which work in both Pi TUI and RPC mode
 * (including T3 Code's interactive composer UI and notifications).
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

const OTHER_OPTION = "Other (custom response)...";

interface AskUserDetails {
	question: string;
	options: string[];
	answer: string | null;
	custom: boolean;
	cancelled: boolean;
}

const AskUserParams = Type.Object({
	question: Type.String({ description: "Short question or prompt title shown in the dialog" }),
	options: Type.Array(Type.String({ description: "Choice label shown to the user" }), {
		minItems: 1,
		description: "Ordered list of selectable choices",
	}),
	allow_other: Type.Optional(
		Type.Boolean({
			description: "Include an 'Other (custom response)...' choice that opens a text input (default: true)",
		}),
	),
});

export default function bsAskUser(pi: ExtensionAPI) {
	pi.registerTool({
		name: "ask_user",
		label: "Ask User",
		description:
			"Ask the user to pick among concrete options via the host UI (clickable choices in T3 Code and Pi TUI). Print any needed context first; never call from headless or dispatched worker threads.",
		promptSnippet: "Ask the user to choose among options via an interactive UI dialog",
		promptGuidelines: [
			"Use ask_user when asking the user to choose among concrete options (print any needed context first).",
		],
		parameters: AskUserParams,
		executionMode: "sequential",

		async execute(_toolCallId, params, signal, _onUpdate, ctx) {
			const options = params.options.map((o) => o.trim()).filter((o) => o.length > 0);
			const makeDetails = (
				answer: string | null,
				custom: boolean,
				cancelled: boolean,
			): AskUserDetails => ({
				question: params.question,
				options,
				answer,
				custom,
				cancelled,
			});

			if (signal?.aborted) {
				return {
					content: [{ type: "text", text: "Prompt aborted before user response." }],
					details: makeDetails(null, false, true),
				};
			}

			if (!ctx.hasUI) {
				return {
					content: [
						{
							type: "text",
							text: "Error: interactive UI is not available in this session; fall back to plain text or stop if running in a worker thread.",
						},
					],
					details: makeDetails(null, false, false),
					isError: true,
				};
			}

			if (options.length === 0) {
				return {
					content: [{ type: "text", text: "Error: ask_user requires at least one non-empty option." }],
					details: makeDetails(null, false, false),
					isError: true,
				};
			}

			const choices =
				params.allow_other === false || options.includes(OTHER_OPTION)
					? [...options]
					: [...options, OTHER_OPTION];

			const selected = await ctx.ui.select(params.question, choices, { signal });
			if (selected === undefined) {
				return {
					content: [{ type: "text", text: "User cancelled the prompt without selecting an option." }],
					details: makeDetails(null, false, true),
				};
			}

			if (selected === OTHER_OPTION) {
				const custom = await ctx.ui.input(params.question, "Type your answer...", { signal });
				const trimmed = custom?.trim() ?? "";
				if (!trimmed) {
					return {
						content: [{ type: "text", text: "User cancelled custom input without entering an answer." }],
						details: makeDetails(null, true, true),
					};
				}
				return {
					content: [{ type: "text", text: `User answered (custom): ${trimmed}` }],
					details: makeDetails(trimmed, true, false),
				};
			}

			return {
				content: [{ type: "text", text: `User selected: ${selected}` }],
				details: makeDetails(selected, false, false),
			};
		},
	});
}
