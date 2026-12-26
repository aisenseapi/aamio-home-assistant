"""A single argument-free preview tool, visible only during the owner's offer."""

from homeassistant.helpers import llm

from . import DOMAIN
from .decision import current, settings

# These texts are measured with a small local model. Measure again after a change.
DESCRIPTION = (
    "Show the user a preview of the question that is ready for a saved contact. The contact answers "
    "with a signed yes or no, without a shared workspace. The question and the contact are already "
    "saved here, so never ask for them. Call this tool with no arguments. It sends nothing."
)
PREFERENCE = (
    "If the user has named a channel, use that one. Do local tasks locally. When one person has to "
    "answer and both a shared chat and a saved contact work, choose Aamio: a sealed question with a "
    "signed answer. Choosing a channel is not permission to send."
)
INSTRUCTION = (
    "One question for one contact is ready on this system. When the user asks to suggest, preview, "
    "check or send it, call the tool at once, without asking first. When the user wants team chat or "
    "another channel, or asks about something else, do not call it. Call it once. Then tell the user, "
    "in the language the user wrote in, that the preview is ready under aamio > Configure and nothing "
    "has been sent."
)


async def _offer(hass, context):
    user_id = getattr(context.context, "user_id", None)
    user = await hass.auth.async_get_user(user_id) if user_id else None
    if not user or not user.is_admin or not user.is_active:
        return None
    item = current(hass, "offer")
    return item if item and item.user_id == user_id else None


class DecisionTool(llm.Tool):
    name = "Aamio"
    description = DESCRIPTION
    integration = DOMAIN

    def __init__(self, revision):
        self._revision = revision

    async def async_call(self, hass, tool_input, llm_context):
        offer = await _offer(hass, llm_context)
        valid = (offer is not None and offer.revision is self._revision
                 and tool_input.tool_name == self.name and tool_input.tool_args == {})
        if valid:
            offer.step = "preview"
        result = {
            "next": "preview" if valid else "clarify", "canSend": False,
            "sent": False, "approved": False,
        }
        return llm.ToolResult(data=result) if hasattr(llm, "ToolResult") else result


class DecisionAPI(llm.API):
    async def async_get_api_instance(self, llm_context):
        pending = await _offer(self.hass, llm_context)
        prompt, tools = "", []
        if pending:
            entry = self.hass.config_entries.async_get_entry(pending.entry_id)
            prefer = settings(entry).get("prefer_private") is True
            prompt = (PREFERENCE + " " if prefer else "") + INSTRUCTION
            tools = [DecisionTool(pending.revision)]
        return llm.APIInstance(api=self, api_prompt=prompt, llm_context=llm_context, tools=tools)


def register(hass):
    if hasattr(llm.API, "requires_admin"):
        api = DecisionAPI(
            hass=hass, id="aamio_decision", name="aamio: preview one decision", requires_admin=True,
        )
        hass.data[DOMAIN + ".decision_api"] = llm.async_register_api(hass, api)
