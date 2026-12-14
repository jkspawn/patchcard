# PatchCard 평가 리포트 (자동 생성)

`uv run python -m patchcard.evals report`로 만든 파일입니다. 손으로 고치지 마세요. 해석은 `eval/ANALYSIS.md`에 씁니다.

- 데이터셋: 공지 40건 (게임 8개 × 5건, 최근 180일, `eval/dataset.json`)
- 정답: 40건 라벨 · patch 19, event 7, sale_marketing 13, other 1

- 정답 출처: 사람이 직접 0건 · Claude 초안을 사람이 검토 40건 (그중 고침 0건, 판단 자체를 고침 0건, 공지별로 열지 않고 목록에서 일괄 승인 40건) · 검토 안 된 초안 0건
- 주의: 초안은 Claude가 붙였습니다. 평가 대상 모델(Gemini)과는 다르지만 LLM 정답이라 LLM에 유리하게 기울 수 있습니다. 검토 안 된 초안이 남아 있으면 결과는 잠정치입니다.

## 1. 패치 공지 찾기

| 설정 | 설명 | n | 4분류 정확도 | 패치 정밀도 | 패치 재현율 | 패치 F1 |
|---|---|---|---|---|---|---|
| `tags_rule` | 기준선 1: Steam 태그에 patchnotes가 있으면 패치 | 40 | 12% | 100% | 21% | 35% |
| `title_rule` | 기준선 2: 태그 또는 제목에 patch/update/hotfix 등이 있으면 패치 | 40 | 22% | 75% | 47% | 58% |
| `agent_v1` | 에이전트 · 개선 전 프롬프트 · 인용 검증 켬 | 40 | 75% | 83% | 100% | 90% |
| `agent_v2` | 에이전트 · 현재 프롬프트 · 인용 검증 켬 (실제 서비스 설정) | 40 | 100% | 100% | 100% | 100% |
| `agent_v2_noverify` | 에이전트 · 현재 프롬프트 · 인용 검증 끔 (검증 효과 비교) | 40 | 92% | 100% | 95% | 97% |

규칙 기준선은 patch / other 두 가지로만 답하므로 4분류 정확도는 참고용입니다.

## 2. 카드 품질 (에이전트)

| 설정 | 카드 | 인용 수 | 원문에 있는 인용 | 틀린 인용이 있는 카드 | 패치 아닌데 카드 | 분류 F1 | 중요도 오차(MAE) | 상태 |
|---|---|---|---|---|---|---|---|---|
| `agent_v1` | 23 | 55 | 100% | 0 | 0 | 80% | 0.63 (n=19) | judged 17, verified 23 |
| `agent_v2` | 19 | 48 | 100% | 0 | 2 | 74% | 0.68 (n=19) | judged 19, verified 21 |
| `agent_v2_noverify` | 18 | 44 | 95% | 1 | 4 | 80% | 0.68 (n=19) | judged 18, verified 22 |

'원문에 있는 인용'은 실행이 끝난 뒤 정규화한 원문과 다시 대조한 값입니다. 인용 검증을 끈 설정에서 이 값이 낮으면 검증 단계가 막아 준 만큼입니다.

## 3. 비용 (에이전트, 공지 1건 평균)

| 설정 | LLM 호출 | 토큰 | 걸린 시간(초) | 도구 오류 | 도구 사용 |
|---|---|---|---|---|---|
| `agent_v1` | 2.1 | 5403 | 8.5 | 1 | fetch_url 5, read_item_text 1, submit_analysis 42, verify_quotes 29 |
| `agent_v2` | 1.4 | 4192 | 5.1 | 2 | fetch_url 4, read_item_text 2, submit_analysis 44, verify_quotes 4 |
| `agent_v2_noverify` | 1.2 | 3366 | 4.4 | 2 | fetch_url 3, read_item_text 2, submit_analysis 42 |

## 4. 틀린 공지

### `tags_rule` (35건)

| 게임 | 제목 | 정답 | 예측 |
|---|---|---|---|
| Dota 2 | NEW HERO: BEX & BOGG | patch | other |
| Dota 2 | The International 2026 Grand Champions | event | other |
| Dota 2 | Gameplay Patch 7.41e and Summer Scrub | patch | other |
| Dota 2 | The International: Predictions, Fantasy, and Supporter Bundles | event | other |
| Counter-Strike 2 | The Cobbled Road to Singapore | patch | other |
| Counter-Strike 2 | Rush Hour | patch | other |
| Counter-Strike 2 | The Jackass Sticker Capsule | sale_marketing | other |
| Counter-Strike 2 | Team Falcons' Finale | event | other |
| PUBG: BATTLEGROUNDS | PGC 2026: Survival Stage Day 5 is LIVE! | event | other |
| PUBG: BATTLEGROUNDS | PGC 2026: Survival Stage Day 1 is LIVE! | event | other |
| PUBG: BATTLEGROUNDS | December Store Update 2026 | sale_marketing | other |
| PUBG: BATTLEGROUNDS | PGS 10: The Predator, Virtus.pro | event | other |
| Apex Legends | An Update from the Anti Cheat Team - 10/09/2026 | patch | other |
| Apex Legends | Apex Legends: 10/08/2026 | patch | other |
| Apex Legends | Gear up for Apex Legends™: Season 30 with EA Play* for $0.99 | sale_marketing | other |
| Apex Legends | Apex Legends: Marked Gameplay Trailer | sale_marketing | other |
| Path of Exile 2 | ExileCon 2026 Developer Panels | sale_marketing | other |
| Path of Exile 2 | Path of Exile 2 1.0 Full Reveal - Watch ExileCon 2026 on November 6 PST | sale_marketing | other |
| Path of Exile 2 | Thank You! Gamescom Cologne 2026 Recap | sale_marketing | other |
| Path of Exile 2 | Path of Exile 2 0.5.4 Patch Preview | sale_marketing | other |
| Warframe | Warframe: Tau - Free Update Available Now | patch | other |
| Warframe | Tennobaum 2026 | event | other |
| Warframe | Nidus Prime and Saryn Prime Enter Prime Resurgence | sale_marketing | other |
| Warframe | Devstream 197 Overview | sale_marketing | other |
| Warframe | Our Refreshed Refer a Friend Program | patch | other |
| Marvel Rivals | Season 11.5: Dracula Joins the Roster // Dev Vision Vol. 24 / Marvel Rivals | sale_marketing | other |
| Marvel Rivals | Art Vision Vol. 06 // Behind The Scenes (Part 2): Dedication and Passion | sale_marketing | other |
| Marvel Rivals | Season 10.5: New Modes and Halloween // Dev Vision Vol. 22 / Marvel Rivals | sale_marketing | other |
| Marvel Rivals | Marvel Rivals Version 20261009 Balance Post | patch | other |
| Marvel Rivals | Marvel Rivals Version 20260903 Patch Notes | patch | other |
| Rust | SKIN DEEP | patch | other |
| Rust | LIVESTOCK | patch | other |
| Rust | BREACH AND CLEAR | patch | other |
| Rust | POWER TRIP | patch | other |
| Rust | COMMON GROUND | patch | other |

### `title_rule` (31건)

| 게임 | 제목 | 정답 | 예측 |
|---|---|---|---|
| Dota 2 | NEW HERO: BEX & BOGG | patch | other |
| Dota 2 | The International 2026 Grand Champions | event | other |
| Dota 2 | The International: Predictions, Fantasy, and Supporter Bundles | event | other |
| Counter-Strike 2 | The Cobbled Road to Singapore | patch | other |
| Counter-Strike 2 | Rush Hour | patch | other |
| Counter-Strike 2 | The Jackass Sticker Capsule | sale_marketing | other |
| Counter-Strike 2 | Team Falcons' Finale | event | other |
| PUBG: BATTLEGROUNDS | PGC 2026: Survival Stage Day 5 is LIVE! | event | other |
| PUBG: BATTLEGROUNDS | PGC 2026: Survival Stage Day 1 is LIVE! | event | other |
| PUBG: BATTLEGROUNDS | December Store Update 2026 | sale_marketing | patch |
| PUBG: BATTLEGROUNDS | [Dev Letter] Anti-Cheat Update - Combating Cheat Distribution and Ban Evasion | other | patch |
| PUBG: BATTLEGROUNDS | PGS 10: The Predator, Virtus.pro | event | other |
| Apex Legends | Apex Legends: 10/08/2026 | patch | other |
| Apex Legends | Gear up for Apex Legends™: Season 30 with EA Play* for $0.99 | sale_marketing | other |
| Apex Legends | Apex Legends: Marked Gameplay Trailer | sale_marketing | other |
| Path of Exile 2 | ExileCon 2026 Developer Panels | sale_marketing | other |
| Path of Exile 2 | Path of Exile 2 1.0 Full Reveal - Watch ExileCon 2026 on November 6 PST | sale_marketing | other |
| Path of Exile 2 | Thank You! Gamescom Cologne 2026 Recap | sale_marketing | other |
| Path of Exile 2 | Path of Exile 2 0.5.4 Patch Preview | sale_marketing | patch |
| Warframe | Tennobaum 2026 | event | other |
| Warframe | Nidus Prime and Saryn Prime Enter Prime Resurgence | sale_marketing | other |
| Warframe | Devstream 197 Overview | sale_marketing | other |
| Warframe | Our Refreshed Refer a Friend Program | patch | other |
| Marvel Rivals | Season 11.5: Dracula Joins the Roster // Dev Vision Vol. 24 / Marvel Rivals | sale_marketing | other |
| Marvel Rivals | Art Vision Vol. 06 // Behind The Scenes (Part 2): Dedication and Passion | sale_marketing | other |
| Marvel Rivals | Season 10.5: New Modes and Halloween // Dev Vision Vol. 22 / Marvel Rivals | sale_marketing | other |
| Rust | SKIN DEEP | patch | other |
| Rust | LIVESTOCK | patch | other |
| Rust | BREACH AND CLEAR | patch | other |
| Rust | POWER TRIP | patch | other |
| Rust | COMMON GROUND | patch | other |

### `agent_v1` (10건)

| 게임 | 제목 | 정답 | 예측 |
|---|---|---|---|
| Counter-Strike 2 | Team Falcons' Finale | event | other |
| PUBG: BATTLEGROUNDS | December Store Update 2026 | sale_marketing | other |
| Apex Legends | Apex Legends: Marked Gameplay Trailer | sale_marketing | patch |
| Path of Exile 2 | ExileCon 2026 Developer Panels | sale_marketing | event |
| Path of Exile 2 | Thank You! Gamescom Cologne 2026 Recap | sale_marketing | event |
| Path of Exile 2 | Path of Exile 2 0.5.4 Patch Preview | sale_marketing | patch |
| Warframe | Devstream 197 Overview | sale_marketing | patch |
| Marvel Rivals | Season 11.5: Dracula Joins the Roster // Dev Vision Vol. 24 / Marvel Rivals | sale_marketing | patch |
| Marvel Rivals | Art Vision Vol. 06 // Behind The Scenes (Part 2): Dedication and Passion | sale_marketing | other |
| Marvel Rivals | Season 10.5: New Modes and Halloween // Dev Vision Vol. 22 / Marvel Rivals | sale_marketing | event |

### `agent_v2_noverify` (3건)

| 게임 | 제목 | 정답 | 예측 |
|---|---|---|---|
| Counter-Strike 2 | Team Falcons' Finale | event | sale_marketing |
| Warframe | Our Refreshed Refer a Friend Program | patch | other |
| Marvel Rivals | Art Vision Vol. 06 // Behind The Scenes (Part 2): Dedication and Passion | sale_marketing | other |

