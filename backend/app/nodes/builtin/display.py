from __future__ import annotations

from pydantic import BaseModel

from app.nodes.base import NodeError, NodeType, Port


HTML_MAX = 2 * 1024 * 1024  # characters of HTML a Display will show


class DisplayConfig(BaseModel):
    buttons: list[str] = []


class Display(NodeType):
    family = "output"
    name = "display"
    title = "Display"
    description = (
        "Shows markdown to the owner in a window on the canvas. Wire the output you want them to read into it. "
        "With `buttons` set (e.g. [\"previous\", \"next\"]) the window shows those buttons and the node waits "
        "for a click, then emits the button's label on `action`. "
        "Wire a video_render `clip` into `clip` to play the take in the window above the markdown, and its "
        "`summary` into `markdown` so the window waits for the render. `clip` also takes any `{storage, path}` "
        "(or a list of them) naming an image (png, jpg, jpeg, webp), audio (wav, mp3, ogg, m4a) or video "
        "(mp4, webm) file in a Storage node; each is shown in order above the markdown. "
        "An image_edit `image` wires into `clip` the same way, to review a still before a video render. "
        "Wire an HTML page into `html` to show it rendered, closed off from TeamAI and with no network; "
        "inline everything it needs."
    )
    inputs = [Port("markdown", "text"), Port("html", "text"), Port("clip", "json", required=False)]
    outputs = [Port("action", "text")]
    tool_optional = ("html",)  # an LLM calling Display as a tool may send only markdown
    Config = DisplayConfig
    ui = {"color": "#5fd0a5"}

    async def run(self, ctx, inputs, config):
        html = inputs.get("html")
        if isinstance(html, str) and len(html) > HTML_MAX:
            raise NodeError(f"html is over the 2 MB limit ({len(html)} characters)")
        # without buttons the input is the step's record; the window reads it from the last-run route
        if not config.buttons:
            return {}
        text = inputs.get("markdown")
        shown = text if isinstance(text, str) else ""
        # the prompt carries the text so the window can show it while the node waits
        action = await ctx.wait_input(shown, {"type": "string", "enum": list(config.buttons)})
        return {"action": action}
