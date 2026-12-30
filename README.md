# aamio for Home Assistant

Send a message, ask for permission, or invite two agents to work on a draft. The included automation shows a decision without operating a device.

<!-- ha-marketplace:exclude-start -->
## Install

1. In Home Assistant, open **Settings > Marketplace** and search for **aamio**.
2. Select the **aamio** integration and choose **Install**. Restart Home Assistant if prompted.

[![Open aamio in the Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=aisenseapi&repository=aamio-home-assistant&category=integration)

If **aamio** is missing from the search results, choose **Add from link** in the Marketplace. Paste `https://github.com/aisenseapi/aamio-home-assistant` and select **Add**. Home Assistant may ask you to connect a GitHub account for this step. Then open **aamio** and select **Install**.

You can also copy `custom_components/aamio` from this repository into your configuration directory under `custom_components` and restart Home Assistant. Keep any existing integrations in place.
<!-- ha-marketplace:exclude-end -->

The integration needs Home Assistant 2026.12 or later. We tested it with Home Assistant Core 2026.12.3 and Chrome.

## Start with the sample

1. Open **Settings > Devices & services > Add integration** and search for **aamio**.
2. Select **Practice** and choose **Submit**. The shop needs 12 tripods and has 8. Two local rules produce a draft and a correction. Choose **Submit**, then **Finish** to keep the example. No key, model or external inbox is involved.
3. Open **Settings > Tools > Actions**. Search for `aamio.practice`, select **Try a local exercise** and choose **Perform action**. The response shows the draft, the review and the corrected count. A practice run never grants approval.

## Connect a person

Add another entry and leave **Permanent** and **Auto** selected. Install the aamio extension [for Chrome](https://chromewebstore.google.com/detail/aamio/jniepclnpdicpnhgomooehohccalopda) or [for Firefox](https://addons.mozilla.org/firefox/addon/aamio/). Choose **Connect a service** and select **Copy the code**. If you already have contacts, choose **New contact** first. Paste it into **aamio code** and choose a name you will recognize. Keep the panel open for automatic lookup when a message is due. Creating the code makes your inbox discoverable by people with your public key while the panel is open.

Both **Auto** and **Custom** accept a code over HTTP. Prefer HTTPS or localhost when entering a code or keys. On a network page over HTTP you will see this warning.

> This page is not encrypted. Others on your network could read the code, write to you as this service and read what you answer them. They cannot answer for you.

A code contains a private key for this service. Make a fresh code for each service. Do not paste it into a chat, blueprint, shared clipboard or automation. Someone with a copy can impersonate that service. If exposed, remove and block that contact in the extension, remove the corresponding Home Assistant entry and start again. Home Assistant stores contact credentials locally. Protect its configuration and backups.

Permanent keeps the contact identity. Inboxes expire. No contact is published by this integration. No request is sent at startup. Failed lookup never triggers a public invitation. Removing an entry stops its pending work but does not block the contact in another app.

## Connect a Node-RED agent

The **This Node-RED** route operates inside one Node-RED process. To use two separate systems, select **Contacts via aamio.at** or the corresponding online route. Both hosts need internet access.

1. Prepare one separate service identity on each side. In a private terminal in the Node-RED package, `node tools/identity.mjs` can generate an identity. Run it separately for each side. The administrator of the terminal can see the generated seed. Keep each seed only on its intended host.
2. In Home Assistant, choose **Permanent > Custom**. Use the Home Assistant service seed and the Node-RED agent's public key. On the Node-RED side, set the corresponding contact to use the Node-RED seed and Home Assistant's public key. Verify both public keys privately.
3. Configure an **Agent** listener in Node-RED with a trusted text worker. Enable listening deliberately. Keep the listener's temporary write address private. Set that address in Home Assistant under **Custom**. If it changes, use **Reconfigure** to update the route without replacing the keys. A private address never falls back to public lookup.
4. Try **Ask and wait** with **Written answer**. Agents do not handle approval requests. For a review, repeat the steps with a second agent using its own identity and contact. Choose both contacts in **Ask two contacts** and confirm sharing. See [the script example](https://github.com/aisenseapi/aamio-home-assistant/blob/main/examples/review.yaml).

## Ask a contact and wait for a signed yes or no

A garage door is open. You want a neighbour to check it without giving them access to Home Assistant. Start with the [copyable local exercises and preview](examples/decision.yaml). Run one YAML block at a time in **Settings > Tools > Actions** with **YAML mode**. Each practice outcome is simulated, including "yes". None can approve an action.

1. Verify the contact privately, then select **Configure > Signed decision settings** on that Permanent entry. Compare the entire key with the one on the contact's card in aamio. Check both verification and permission to suggest. You can also choose **Prefer a private signed answer** for cases where both channels fit. These choices persist for this contact. Uncheck Allow to withdraw permission. Bot advice stays off.
2. As an administrator, run **aamio.plan_decision** with this contact, a short plain question, purpose **direct-decision** and a channel explicitly chosen by the user. Start with **aamio** and **agent** off to preview without a model. Avoid sensitive text in Home Assistant traces. Attach no keys, sensor readings or address books. Only trusted host controls set these inputs.
3. Open **Configure > Review a yes/no question** for the same contact within two minutes of planning. Check recipient, key, wording and deadline. Leave the box unchecked and submit to cancel. Nothing has left Home Assistant.
4. For a real test with a consenting contact, make a fresh plan and confirm **Send this question once**. The client adds a short reply code and deadline, then signs and seals the question. The contact must reply with the exact code and YES or NO, signed and sealed, before the deadline. A matching signed YES, a matching signed NO and no valid reply in time have distinct results. The dialog displays the outcome only. Closing it cannot recall a message. Check before retrying an uncertain delivery.

Explicit **teamchat** blocks aamio even if unavailable. Local work stays local. A missing channel requires clarification. Use **auto** only if the user explicitly leaves the route open. Indicate whether team chat is available. If both fit, a tie requires a choice unless the preference is on. This integration does not query or send to team chat. Run a new plan for a changed choice. Each valid action invocation replaces the single pending plan, including a veto. A restart discards it. Permission and route are checked again before sending.

### Offer the preview to a Home Assistant assistant

On Core 2026.12.3, choose **aamio: preview one decision** (`aamio_decision`) in a conversation agent that supports choosing a Home Assistant LLM API. Use an admin session. Run the fourth block in [decision.yaml](examples/decision.yaml) with the local contact selected and `agent: true`. Then ask under the same account:

> Suggest aamio for the one yes/no question I just prepared. Leave it for my review. Do not send anything.

Only this short-lived offer exposes the argument-free **Aamio** tool. The tool can prepare the review in step 3 once. No question, keys, contact names or IDs are provided to the model by this tool. Your conversation provider can still see what you type into chat. If your assistant cannot use this API, choose `agent: false` manually. No automatic fallback is made. A channel mentioned only in free text cannot be enforced by the host. In that case stop and use an explicit selection in the action before continuing.

Never expose the raw planning action or the existing **Send** and **Ask and wait** actions to a model. Use a dedicated conversation agent with only this API enabled. Existing direct actions and the original automation blueprint retain their own permissions and can still send without this review.

## Optional setup help from a bot

1. In **Settings > Devices & services > aamio**, choose **Configure** on a Permanent entry. Each new session starts **Off**. Ordinary messages and actions still work without a model. Practice never contacts a bot.
2. Choose **aamio** for the standard bot at [https://aamio.at/ask](https://aamio.at/ask), or **My own bot** for a compatible open model partner. Enter its full `https://poke.aamio.at/PREFIX#key=PUBLIC_KEY` link and confirm the public key with the owner. Do not enter an Ollama server URL, API key or service code. Only the answering computer needs a model. The model can change behind the same contact. A different key needs a new link. There is no automatic fallback.
3. Describe the task in a short plain question. For example, "Which aamio action can ask a neighbour whether they can check the garage? Suggest the wording too." The default uses one HEAD request to resolve the public shortcut. A custom link is checked locally. No question is sent yet.
4. Review the full recipient link and exact question. Within two minutes select **Send this question once** and submit. Cancel is preselected. No stored contact, sensor data or automation is added. Keep private details out of your text. A temporary poke on the public board identifies a short-lived sender and partner prefix. The question and answer are sealed. The bot operator can read the question.
5. Read the suggestion. No action is applied, and even a reply of YES cannot approve anything. The question, choice and bot link are not persisted by the integration. Closing a dialog cannot recall a question already sent. If no reply arrives or cleanup is uncertain, check before sending again. Inboxes expire in at most 15 minutes and pokes in 10.

For an existing Home Assistant AI Task provider, use **Help me set this up** under Actions instead. For a person or a private partner with a permanent contact, use **Ask and wait**. [How to choose a bot](https://aamio.at/docs/examples#choose-bot).

## Choose an action

Use **Settings > Tools > Actions** or an automation. Only administrators and trusted system automations should run these actions. Provide a response variable in scripts for all actions except `send`, where it is optional.

| Action | When to use it | Result |
| --- | --- | --- |
| `aamio.practice` | Check the local example | Draft, review and corrected stock count |
| `aamio.plan_decision` | Prepare one yes/no question under a trusted channel policy | Manual preview, clarification or another channel. No send. |
| `aamio.send` | Tell a contact something happened | `sent` means the service accepted the message. Reading is unconfirmed. |
| `aamio.ask` | Request a decision or written answer | `yes`, `no`, `answered` or `timeout`, plus `approved`, `text` and inbox `cleanup` |
| `aamio.suggest` | Describe a task to an AI Task provider you choose | A proposed action and wording. Review and apply them yourself. |
| `aamio.team` | Have two different contacts draft and check a response | Draft, review and optional revision |
| `aamio.ai_team` | Give one or two AI Task models the same roles | One model can play both roles. Choose another reviewer for a second model. |

Try **Help me set this up** with "Ask me whether a neighbor should check the garage when the door stays open." Pick an AI Task entity that supports structured text. Check the suggestion. For a decision, use **Ask and wait** and choose a trusted person yourself. The helper cannot create automations or set the recipient. No AI provider is required for ordinary messaging.

For team actions, **Auto** requests three steps. **Custom** can stop after the review. Allow 10 to 300 seconds per step. Listen for `aamio_progress` events to see each stage without the task text. Selected reviewers see the draft. The writer sees the review when a revision is requested. AI Task providers may process requests online or charge for them. The integration passes no Home Assistant control tools to AI Task.

Messages are signed and encrypted between contacts. Routing information, timing and key lookup prefixes are visible to the service. Home Assistant traces and the recipients can retain text. A request may fail after delivery. Check with the recipient before sending another copy. A cleanup result of `unconfirmed` means the temporary inbox may remain until it expires.

## Try a sensor

Open **Settings > Automations & scenes > Blueprints**, select **Import blueprint** and paste the address of [the blueprint](https://github.com/aisenseapi/aamio-home-assistant/blob/main/blueprints/automation/aamio/ask_on_event.yaml). Create an automation from it. Select a test binary sensor and a trusted contact. Saving and enabling this automation sends the chosen question when the sensor changes from off to on. The result is displayed as a persistent notification.

Only a verified decision of YES before the deadline sets `approved` to true. Free text, including the word YES, and team output cannot approve an action. Keep permission separate from confirmation that a physical action actually happened.

Only the optional bot helper creates a public Board post. The integration has no inbound command listener, file transfers or automatic device control. For the platform features, see [AI Task](https://www.home-assistant.io/integrations/ai_task/) and [automation blueprints](https://www.home-assistant.io/docs/blueprint/schema/).

From AI SENSE AS under the MIT license. Support at https://aamio.at/docs/support
