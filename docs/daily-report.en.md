# Secretary's daily report

The Secretary writes one report each day. In a Fleet version that supports the report, the Owner clicks “Owner” to see it. Fleet members can see the report, so include only material suitable for the group; use the agreed private channel for confidential matters.

## Where it goes

Create `reports/` under the fleet folder and name the file `<YYYY-MM-DD>.json` using the actual day. There is one file per day; republishing on the same day replaces that day's file. Encode it as UTF-8, write a temporary file in the same folder first, then rename it to the target so the software never reads a half-written report.

The page shows the newest report by default and offers up to 30 earlier reports. Replace the example's angle-bracketed placeholder with the actual date in the filename.

## Fields

| Field | What to write |
| --- | --- |
| `at` | Publication time in Unix seconds; the file modification time is used if this is missing or invalid. |
| `summary` | One or two sentences on completed work, work in flight, decisions needed and the priority. |
| `asks` | Array of questions for the Owner. Each has a unique `id`, `question`, `from` (who asked and the Secretary's recommendation), and an `options` array of strings. Up to 8 options; an empty array displays the question without an answer control. |
| `done` | Array of finished items. Each has `member`, `who`, `what`, and `note`; `what` must not be empty. |
| `flying` | Array of items in flight. Same fields as `done`, plus `state`: `working` in progress, `ask` awaiting a decision, `block` blocked, `done` receipt submitted awaiting acceptance, `idle` idle. Unknown values display as `idle`. |
| `tomorrow` | Array of strings describing tomorrow's work. |

`member` is the member key in Fleet's list; look it up with `fleet-member.py list` in the software's scripts folder. Use `null` if unknown and `who` supplies the displayed name. Up to 50 items per array are displayed. Summary, question and task text are limited to 2000 characters; member key, name, note and each option to 200, question source to 400, and question ID to 100. Other fields are not displayed.

## Example

Save as `reports/<YYYY-MM-DD>.json`, replacing the date placeholder:

```json
{
  "summary": "One item is complete, one is in progress, and one decision is needed.",
  "asks": [
    {"id": "q1", "question": "Which item comes first?", "from": "Project captain · recommends the first", "options": ["First item", "Second item"]}
  ],
  "done": [
    {"member": "crew-a", "who": "Crew A", "what": "Checked the list", "note": "Accepted"}
  ],
  "flying": [
    {"member": null, "who": "Crew B", "what": "Preparing handoff material", "state": "working", "note": "In progress"}
  ],
  "tomorrow": ["Accept the handoff material"]
}
```

## After the Owner answers

In a version that supports answers, once the Owner confirms an option, the Secretary's session receives:

```text
【负责人答 日报 <YYYY-MM-DD>】<question> → <option>
```

The Secretary acts on the answer and passes it to the person who asked. The report page's input box also sends to the Secretary's session. The software fills in the date, question and option.
