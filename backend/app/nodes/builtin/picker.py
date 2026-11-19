from __future__ import annotations

from pydantic import BaseModel

from app.nodes.base import NodeError, NodeType, Port


class PickerConfig(BaseModel):
    prompt: str = "Choose one"


def parse_choices(raw) -> list[dict]:
    """The `choices` input as [{value, label, details}]; NodeError for anything else."""
    if not isinstance(raw, list):
        raise NodeError("choices must be a list of {value, label, details?}")
    out = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict) or item.get("value") is None:
            raise NodeError(f"choice {i + 1} needs a `value`")
        label = item.get("label")
        if not isinstance(label, str) or not label.strip():
            raise NodeError(f"choice {i + 1} needs a text `label`")
        out.append({"value": item["value"], "label": label, "details": item.get("details")})
    return out


class Picker(NodeType):
    family = "output"
    name = "picker"
    title = "Picker"
    description = (
        "Lets the owner click one of a list of choices, then emits that choice's original `value`. "
        "Wire a list of `{value, label, details?}` into `choices` (build it from any upstream list with a "
        "Python code step): `label` is the button's text, `details` an optional line, object or list shown "
        "under it, and `value` any JSON, kept exactly as given. Labels may repeat; each choice is told apart "
        "by its position. The node waits for the click and only accepts one of the choices shown for this "
        "run and iteration. An empty list fails the node with a clear message instead of waiting."
    )
    inputs = [Port("choices", "json")]
    outputs = [Port("value", "any")]
    Config = PickerConfig
    ui = {"color": "#5fd0a5"}

    async def run(self, ctx, inputs, config):
        choices = parse_choices(inputs.get("choices"))
        if not choices:
            raise NodeError("nothing to choose from: the choices list is empty")
        # the owner answers with a choice's id (its position); the original values never leave the engine
        shown = [{"id": str(i), "label": c["label"], "details": c["details"]} for i, c in enumerate(choices)]
        schema = {"type": "string", "enum": [c["id"] for c in shown], "x-choices": shown}
        answer = await ctx.wait_input(config.prompt, schema)
        if answer not in schema["enum"]:
            raise NodeError("the answer is not one of the choices shown")
        return {"value": choices[int(answer)]["value"]}
