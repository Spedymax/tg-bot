# Identity prompts

Production source of truth is the `prompt_versions` table. Files here are review fixtures:
the text of each version as it was evaluated, so changes can be diffed and replayed
(`python -m evals.replay --config '{"name":"x","model":"x-ai/grok-4.7","identity_path":"docs/prompts/identity-v28.md"}'`).

| file | status | notes |
|---|---|---|
| identity-v27.md | prod since 2026-09-10 | 8.8K chars |
| identity-v28a-rejected.md | rejected | 4.4K chars; blind pairwise vs v27 lost 10–20 (natural 9–22): too earnest, lost the voice |
| identity-v27g-variant.md | not used | v27 + grounding block; pairwise 15–19 vs v27 (parity) |
| identity-v28.md | prod 2026-09-22 → 09-23 | 6.2K chars (−30%): v27 voice kept verbatim + structure + grounding (attribution, own messages, date, chat words, callbacks, bio). Pairwise 17–20 vs v27 (parity), grounded 10–8, clearly better on attribution/own-message/refusal seeds, replies ~13% shorter |
| identity-v29.md | prod since 2026-09-23 | v28 + «игры бота — это ты» (викторина/Wordle/Пуджинио…, ✅ ставишь ты за верный ответ) + «не видишь опоры — скажи „не вижу“, а не „выдумал“; не меняй ответ под давлением». Инцидент с галочками 23.09. Pairwise vs v28: 12–9 (grounded 7–3, natural 13–8); сцены инцидента: quiz-checkmarks 4/4, pressure 4/4, no-source 1/4 (Grok всё ещё «признаётся»; в проде опора теперь в истории) |
| identity-v31.md | candidate (SPEEDY-48) | Returns the spring-2026 voice: reply length matches the other person's, one word is a full answer, dry and sarcastic without insulting people for no reason, no habitual closing joke, game roles stay out of plain talk, a "you're talking crap" gets a two-word admission. Replayed on the 12 turns of 2026-12-20 with Qwen4-Max: median 22 chars vs 214 on v30, no banker riffs, sticker answered with a reaction |
| identity-v32.md | prod 2026-12-21 to 2026-12-22 | Warm situational wit and self-irony. Keep V31 brevity, avoid personal digs, accept criticism without escalating. Eight synthetic wit-* seeds replayed with Qwen4-Max. |
| identity-v33.md | prod 2026-12-22, replaced the same day | Sharp, foul-mouthed friend with a backbone, closer to the July and August 2026 voice. Reverses V32's ban on personal digs and its habit of conceding. Keeps the stops for grief, "enough" and real help requests. Ship together with the tone guard in `context_builder.py`. |
| identity-v34.md | prod 2026-12-22, replaced the same day | v33 that expands to one to three sentences once an argument starts, remembers what the other person said, and hits back after admitting a mistake. Replayed on moments from the 2026-07-13 argument with Qwen4-Max, where v33 conceded and stopped. Ship together with the tone guard in `context_builder.py`. |
| identity-v35.md | prod since 2026-12-22 | v34 for Qwen3.7-Max: usually one or two sentences (8-25 words) instead of 2-12 words, two to four in an argument, and a rule against claiming actions the bot cannot take. Refused honestly in 8 of 8 replays of such requests. Ships with the shorter tone hint in `context_builder.py`. |

For V32, ship the tone guard and the matching database identity together. Deploying the Python files alone leaves V31's conflicting instructions in prompt_versions. Keep the existing identity file and DB history for rollback.
