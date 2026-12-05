# Разбор карты LegionTD X3 2.9

Файл: `LegionTD X3 2.9(p).w3x` (2.9 МБ, 2011 год, авторы Lisk / eGze). Сейчас лежит в корне `~/Projects/warcraftsim`, в git не добавлен.

Разбор сделан на Маке 2026-12-05, только чтением архива. В игре карта не запускалась.

Как повторить: `tools/extract_map.py` достаёт файлы, `tools/list_builders.py` печатает строителей. Номера строк ниже — по извлечённому `war3map.j`.

## Архив

- Заголовок `HM3W` на 512 байт, дальше обычный MPQ версии 0. Списка файлов нет (карта защищена), но файлы читаются по известным именам.
- `war3map.j`: 546 КБ, 16 170 строк. Имена функций и переменных перемешаны, текст правится.
- Объектных файлов `war3map.w3u` / `.w3t` нет: данные юнитов лежат таблицами `Units\*.slk` и `Units\CampaignUnitFunc.txt` прямо в карте.

## Точки для вшивания обвязки

Обвязка warcraftsim (`warcraftsim/data/mapbuild.py`) правит скрипт карты по текстовым зацепкам.

| Зацепка | В карте | Нужна для |
|---|---|---|
| `globals` / `endglobals` | есть, по одной | любого вшивания |
| `function main takes nothing returns nothing` | есть | любого вшивания |
| `call RunInitializationTriggers()` | есть | вызов `W3S_Init()` в конце `main` |
| `call MeleeStartingAI()` | нет | полного режима (`inject_harness`) |
| `call MeleeInitVictoryDefeat()` | нет | полного режима |
| `call InitBlizzard()` | нет (встроен в `main`) | фиксации seed |

Вывод: `inject_harness` на этой карте упадёт. Лёгкий режим `inject_observer` требует только первые три зацепки и пройдёт, но он только наблюдает. Нужен третий режим: вшивание как у наблюдателя, но с выдачей приказов.

## Слоты и игроки

- `config`: 10 игроков. Слоты 0–7 — люди (`MAP_CONTROL_USER`), слоты 8 и 9 — компьютеры (команды королей и крипов).
- Карта считает игроком только слот, который управляется человеком и играет: проверка `GetPlayerController(...)==MAP_CONTROL_USER` вместе с `PLAYER_SLOT_STATE_PLAYING` стоит в 9 функциях-фильтрах (строки 1666–9750) и в строке 13854.
- Агент warcraftsim по умолчанию сидит в слоте компьютера. Варианты: посадить агента в слот человека (`WgcSlot.user` в `warcraftsim/data/wgc.py` это умеет) или заменить эти 10 проверок.

## Старт игры и режимы

- Режим задаёт игрок 0 в чате: `-ap`, `-ar`, `-db` и флаги `-ni`, `-mm`, `-sm`, `-hg`, `-nm`, `-ns`, `-20`, `-30` (обработчик около строки 9408, регистрация на строках 14998–15000).
- На старте идёт таймер «Game starts in» на 10 или 20 секунд (строки 1533–1537).
- Что происходит, если режим не ввести, до конца не прослежено.
- Обвязка печатать в чат не умеет: режим надо включать из вшитого кода, вызывая триггеры карты напрямую.

## Тестовые команды

В карте есть отладочные команды в чате: `-gold`, `-lumber`, `-level`, `-spawn`, `-spawnall`, `-next`, `-start`, `-buildall`, `-king`, `-heal`, `-clear`, `-debug` и другие. Они доступны только игроку с именем `WorldEdit` или `Lisk` (строка 4554).

Для обучения это полезно: можно начинать сразу с нужной волны и выдавать нужное золото.

## Таймеры

- Между волнами: `StartTimerBJ(C, ...)` на 90 / 60 / 30 секунд и по таблице `Nv[волна]` (строки 1619, 3759, 3981, 4138).
- В скрипте 55 вызовов `TriggerSleepAction` / `PolledWait`. Как они ведут себя при ускоренных часах обвязки, покажет только запуск.

## Строители и бойцы

14 строителей рас по 6 базовых бойцов; у 198 юнитов есть улучшение (`Upgrade=`). Ещё 6 строителей `New Race 1–6` — пустые заготовки.

| Код | Строитель | Базовые бойцы |
|---|---|---|
| `u000` | Mech | Peewee, Infantry, Captain, Tempest, Cyborg, Neotank |
| `u001` | Beast | Gnoll Warrior, Ogre Basher, Harpy, Troll Fighter, Grizzly, Spawn of Dragon |
| `u002` | Shadow | Bone Warrior, Carrion Spitter, Gateguard, Overseer, Nightmare, Lord of Death |
| `u003` | Nature | Ent, Ranger, Sprite, Tree of Travel, Halfbreed, Yggdrasil |
| `u00C` | Element | Proton, Aqua Spirit, Watcher, Mudman, Disciple, Seer of Darkness |
| `u00G` | Ghost | Specter, Wanderer, Phantom, Outcast, Apparition, Dark Priest |
| `u00H` | Demi-Human | Goblin Scientist, Servant, Tribesman, Medicine Man, Harlot, Minotaur |
| `u00I` | Hybrid | Morph Tier 1–6 (случайные бойцы) |
| `u00J` | Marine | Hatchling, Egg Sack, Bottom Feeder, Mermaid, Komodo, Sea Giant |
| `u00K` | Goblin | Assisstant, Goblin Gunman, Skydiver, Goblin Scholar, Brawler, Assault Tank |
| `u00L` | Arctic | Tuskarr, Frost Wolf, Ice Troll Witch Doctor, Polar Bear, Wendigo, Young Frost Dragon |
| `u00N` | Elf | Colt, Novice, Wind Archer, Prisoner, Druid, Moon Guard |
| `u00P` | Dwarf | Crossbowman, Dwarven Warrior, Flying Machine, General, Shield Breaker, Dwarven Paladin |
| `u00S` | Blood Orc | Watcher Ward, Fel Orc Grunt, Kodo Beast, Fel Knight, Warlock, Pillar of Fire |

Отдельно: `h0CQ` Worker (строит одно здание `h0CU`). Наёмники: здания `h05E` Barracks и `h0CA` Elite Barracks. Рабочие на дерево: `h023` Town → `h025` Wisp.

Не разобрано: какой строитель соответствует «пророку», таблица волн крипов, стоимость и характеристики бойцов (лежат в `Units_UnitBalance.slk` и `Units_UnitWeapons.slk`).
