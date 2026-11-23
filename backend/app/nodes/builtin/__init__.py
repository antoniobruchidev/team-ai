from __future__ import annotations

from app.nodes.builtin.agent_step import AgentStep
from app.nodes.builtin.app_service import AppService
from app.nodes.builtin.codespace import CodespaceNode
from app.nodes.builtin.condition import Condition
from app.nodes.builtin.display import Display
from app.nodes.builtin.docker_service import DockerService
from app.nodes.builtin.goal import Goal
from app.nodes.builtin.guard import Guard
from app.nodes.builtin.human_input import HumanInput
from app.nodes.builtin.image_edit import ImageEdit
from app.nodes.builtin.llm_call import LlmCall
from app.nodes.builtin.loop import Loop
from app.nodes.builtin.operator import Operator
from app.nodes.builtin.picker import Picker
from app.nodes.builtin.python_code import PythonCode
from app.nodes.builtin.storage import Storage
from app.nodes.builtin.text import Text
from app.nodes.builtin.unhost import Unhost
from app.nodes.builtin.video_render import VideoRender
from app.nodes.builtin.webhook_input import WebhookInput
from app.nodes.builtin.webhook_post import WebhookPost
from app.nodes.group import GroupNodeType
from app.nodes.registry import Registry

# Later tasks append their node classes here.
BUILTIN_NODES: list[type] = [Goal, Text, Condition, Loop, HumanInput, WebhookInput, WebhookPost, PythonCode, LlmCall, Operator, Guard, Display, Picker, CodespaceNode, Storage, VideoRender, ImageEdit, Unhost, AppService, DockerService, AgentStep]


def register_builtin(registry: Registry) -> None:
    for cls in BUILTIN_NODES:
        registry.register(cls())
    registry.register(GroupNodeType(registry))
