from __future__ import annotations

from pydantic import BaseModel

from app.nodes.base import NodeType, Port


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
        "An image_edit `image` wires into `clip` the same way, to review a still before a video render."
    )
    inputs = [Port("markdown", "text"), Port("clip", "json", required=False)]
    outputs = [Port("action", "text")]
    Config = DisplayConfig
    ui = {"color": "#5fd0a5"}

    async def run(self, ctx, inputs, config):
        # without buttons the input is the step's record; the window reads it from the last-run route
        if not config.buttons:
            return {}
        text = inputs.get("markdown")
        shown = text if isinstance(text, str) else ""
        # the prompt carries the text so the window can show it while the node waits
        action = await ctx.wait_input(shown, {"type": "string", "enum": list(config.buttons)})
        return {"action": action}
