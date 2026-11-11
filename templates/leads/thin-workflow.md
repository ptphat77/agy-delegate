---
name: delegate
description: >
  Lead/worker workflow (agy-delegate): plan, get approval, write specs and put tasks on the board; a dispatcher hands each task to a fresh headless worker CLI; review, verify, accept or send back.
  Use when the user types "/delegate <request>", "/delegate review", or asks to delegate / split work with workers.
---
<!-- {{MARK}}: thin pointer so Antigravity lists /delegate; regenerate with `{{BOARD}} init`. No procedure here. -->

Request: the text the user typed after `/delegate` (if empty, infer it from the conversation).

Open `.agents/skills/delegate/SKILL.md`, read it all, then follow it (section "If you are Antigravity"). Do not add steps or skip the stops that wait for the user's approval.
