# Codex HUD

A three-line status line for the Codex CLI. See the current project and Git branch, how much context a thread has used, and how much quota the account has used before its next reset.

![Codex HUD showing the example-project repository, context usage, two quota windows, and session token counts](preview.png)

The preview uses sample values. It shows 79% used in the five-hour window and 26% used in the weekly window. The figures and countdowns in your terminal come from your account.

## Install

**Copy this prompt into Codex**

```text
Add the GitHub repository yangsui9999/codex-hud as a Codex plugin marketplace, install codex-hud@yangsui9999, and verify that the plugin is enabled.
```

**Manual installation**

You need Git, Python 3.9 or newer available as `python3`, and a Codex CLI with custom status line support. These steps have been tested on macOS with Codex CLI 0.174.0.

```sh
codex plugin marketplace add yangsui9999/codex-hud
codex plugin add codex-hud@yangsui9999
```

## Select the HUD

1. Start Codex in your project directory with `codex -c 'tui.alternate_screen="always"'`. Full-screen mode gives the footer room for all three lines.
2. Open `/experimental` and enable **Custom status line** if needed. Restart Codex after changing this setting.
3. Open `/statusline`, choose **Choose a status line provider**, and select **Codex HUD**. Press Esc to return to the conversation. The selector marks the active provider as **Codex HUD (current)**.

To reopen an existing thread, run `codex -c 'tui.alternate_screen="always"' resume` from its project. If the provider is missing from the selector, press F2 to see discovery messages. These commands show the installed plugin and its Python launch path.

```sh
codex plugin list --marketplace yangsui9999
codex mcp get codex-hud
```

## Read the footer

| Row | What it shows |
| --- | --- |
| Model and project | The model, reasoning effort, project directory, Git branch and agent state. A detached checkout shows the project without a branch name. Use a Nerd Font such as Hack Nerd Font Mono for the icons. |
| Context and quota | Context tokens as a share of the thread's effective context window. Quota bars show the percentage **used** and the time until reset. When both quota windows are available, the five-hour window is on the left and the weekly window is on the right. A single window carries its own label. |
| Tokens and cost | Cumulative input and output tokens for the thread, the share of input served from cache, and the reported session cost in dollars or credits. The cost appears when Codex supplies it. |

HUD identifies quota windows by duration. A 300-minute window at 0% is a valid five-hour window. A zero-minute slot has no window to display. If your account reports only a weekly quota, the footer shows only the weekly bar. In narrow terminals, the HUD gives the percentages priority over the bars.

The provider runs locally over stdio using the Python standard library. It reads the footer data Codex supplies and local Git metadata. If a custom model provider leaves quota data empty, the HUD looks up the active thread in the local Codex state database and reads the latest matching quota event in its session file.

## Run the tests

From the repository root, run the provider's stdio protocol and rendering tests.

```sh
python3 -I -S -B test_statusline.py -v
```

## Credits and license

Codex HUD adapts OpenAI's status line example and uses a layout inspired by AGY HUD. The code is distributed under Apache-2.0. [OpenAI example](https://github.com/openai/codex/tree/main/codex-rs/skills/src/assets/samples/create-statusline) · [AGY HUD](https://github.com/lllopic/agy-hud) · [License](LICENSE)
