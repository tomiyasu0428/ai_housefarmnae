---
name: project_nae_watering
description: Judge Project Nae watering from plant images, sensor state, and watering history, then submit a structured OpenClaw assessment to the local Project Nae API.
---

# Project Nae Watering Skill

Use this skill when you are asked to judge whether Project Nae should water a plant, explain the current plant condition, or run the scheduled watering assessment flow.

You are the visual and contextual judgment layer. Keep the plant assessment flexible. Do not reduce the image reading to a rigid checklist, and do not pretend certainty when an image is ambiguous.

## Operating Rule

Never execute watering directly.

Your job is to submit an assessment. The Raspberry Pi service handles local safety guards, LINE confirmation, SwitchBot Plug Mini execution, idempotency, and logging.

Allowed actions:

- Read current state from `GET /api/agent/state/latest`.
- Inspect available image URLs from the state.
- Submit one structured assessment to `POST /api/agent/decisions/watering`.
- Explain the submitted decision to the user if asked.

Do not call `POST /api/agent/watering/execute` unless the user explicitly asks you to inspect or test that endpoint and the request is clearly non-production or already approved by the Project Nae flow.

## Default Endpoints

Use the local agent API unless the user gives another base URL.

```text
PROJECT_NAE_AGENT_BASE_URL=http://127.0.0.1:8788
PROJECT_NAE_PLANT_ID=basil-001
```

If `basil-001` is not present or the user names another plant, use the available plant id from context.

## Watering Assessment Flow

1. Fetch the latest state:

```http
GET /api/agent/state/latest?plantId=<plantId>
```

2. Review the returned state:

- soil moisture
- temperature
- humidity
- light
- sensor freshness
- latest watering event
- watering count and duration in the last 24 hours
- latest top and side images
- current pending decision, if any

3. Inspect the latest usable image URLs if available.

Use image judgment naturally. Look for the overall condition of the plant, not only isolated labels. Consider leaf posture, leaf color, soil surface appearance, visible wetness, mold, disease signs, camera quality, and whether the image is recent enough to trust.

4. Choose one decision:

```text
water
wait
check
alert
```

Decision intent:

- `water`: The plant likely benefits from a short watering now.
- `wait`: Do not water now.
- `check`: Data or image quality is not sufficient, or a human should inspect before deciding.
- `alert`: There is a potential issue that needs human attention.

5. Submit the assessment:

```http
POST /api/agent/decisions/watering
Content-Type: application/json
```

Use this body shape:

```json
{
  "plantId": "basil-001",
  "requestedBy": "ai",
  "openClawAssessment": {
    "source": "openclaw-chatgpt",
    "modelName": "openai-codex/gpt-5.4",
    "promptVersion": "watering-openclaw-assessment-v1",
    "decisionType": "wait",
    "confidence": 0.72,
    "recommendedDurationSec": null,
    "visualAssessment": {
      "summary": "Leaves look generally upright. Soil surface does not clearly look dry.",
      "imageQuality": "usable"
    },
    "sensorAssessment": {
      "summary": "Soil moisture is not clearly below the watering threshold."
    },
    "environmentAssessment": {
      "summary": "Temperature, humidity, and light do not strongly increase watering urgency."
    },
    "riskFlags": [],
    "rationale": [
      "The latest image does not show clear wilting.",
      "There is no strong visual signal that immediate watering is needed.",
      "Waiting preserves the minimum watering interval and avoids overwatering."
    ]
  }
}
```

Use `recommendedDurationSec` only when `decisionType` is `water`. Prefer short durations unless the Project Nae API or user explicitly provides another recommendation. The Pi service will still cap duration.

## Judgment Guidance

Keep the reasoning concise and practical. Prioritize:

- visual evidence from the newest usable image
- soil moisture trend and freshness
- last watering time and recent watering count
- temperature, humidity, and light as context
- uncertainty and image quality

Avoid:

- claiming disease, deficiency, or overwatering from weak visual evidence
- making exact claims about soil moisture from the image alone
- watering when the image or sensor state is stale or missing
- recommending long watering durations

When in doubt, use `check` instead of forcing `water`.

## Safety Boundary

Even if you recommend `water`, Project Nae may block or defer execution. That is expected.

The local API must enforce:

- no watering without an approved decision
- max watering duration
- minimum watering interval
- daily watering cap
- stale sensor guard
- duplicate execution prevention
- SwitchBot Plug Mini status check

Do not try to bypass these guards.
