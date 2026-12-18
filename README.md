# Cricket Tournament Arena V3

## Features
- Tournament categories: SOLO, TEAM, MIXED
- Match formats: T5, T10, T20, T30
- Custom team squad size (1–30 players)
- Solo registration and admin approval
- Team registration with exact squad-size validation
- Every team member must have opened the bot and sent /start
- Team and solo fixtures
- Manual innings score updates (two innings)
- Live match list
- Proper 1v1 challenge invite with Accept/Decline buttons
- Accepted 1v1 challenge automatically creates a solo fixture
- Player batting/bowling/fielding statistics
- Runs leaderboard and configurable MVP ranking
- Team points table and NRR based on legal balls

## Android setup
1. In Telegram, open https://t.me/BotFather.
2. Send `/newbot`, follow the prompts and copy the token privately.
3. Open https://replit.com on Android and create a Python project.
4. Replace `main.py` with this package's `main.py`.
5. Add a `requirements.txt` file containing `python-telegram-bot==22.8`.
6. In Replit Secrets, add `BOT_TOKEN` = your BotFather token.
7. Run the project. Open your bot and send `/start`, then `/myid`.
8. Copy your numeric Telegram ID. Stop the project and add `ADMIN_IDS` = your numeric ID in Secrets.
9. Run again. The admin menu should appear.

Never paste the bot token in chat, screenshots, GitHub or source code. If exposed, revoke it in BotFather and generate a new one.

## Admin workflows
### Create a tournament
Send:
`Tournament name | SOLO/TEAM/MIXED | T5/T10/T20/T30 | Squad size`

Example:
`Summer Cup | MIXED | T20 | 8`

SOLO tournaments automatically use squad size 1.

### Approvals
Open Admin Panel -> Approvals and tap Approve or Reject for each solo entry/team.

### Register a team
User sends:
`Tournament ID | Team name | Player Telegram IDs (comma-separated)`

Example:
`1 | Smashers | 111111,222222,333333`

Include the captain's own Telegram ID. Exactly the configured squad size is required. All players must first send `/start` to the bot.

### Create a match
Admin sends:
`Tournament ID | SOLO/TEAM | Side 1 database ID | Side 2 database ID | Date/time`

Side IDs are database IDs shown in the approval/team/entry records, not Telegram IDs.

### Update innings
Admin sends:
`Match ID | Innings 1/2 | Runs | Wickets | Overs`

Example:
`5 | 1 | 142 | 6 | 19.4`

Cricket overs notation is parsed correctly: `19.4` = 19 overs and 4 balls, not 19.4 decimal overs. Enter innings 1 first and innings 2 second. The match is marked complete after innings 2; the winner is determined by runs. A tie is recorded when totals are equal.

### Add individual player statistics
Admin sends:
`Match ID | Telegram ID | Innings | Runs | Balls | 4s | 6s | Wickets | Runs conceded | Balls bowled (balls) | Catches`

Example:
`5 | 123456789 | 1 | 45 | 32 | 4 | 2 | 1 | 18 | 12 | 1`

One player can have a batting/bowling record per innings. Adding the same player/match/innings again updates that record.

## Points and statistics rules
- Team win = 2 points; tie = 1 point each; loss = 0.
- NRR = runs scored per legal ball rate × 6 minus runs conceded per legal ball rate × 6. Overs are stored as total legal balls, including partial overs.
- This starter's NRR does not yet apply all official exceptions such as all-out innings being counted as full quota overs, abandoned matches, DLS, or no-results.
- Player batting average currently displays runs per recorded innings, not official average excluding not-outs, because dismissal/not-out data is not collected.
- MVP is a transparent configurable points formula: runs + 20 per wicket + 10 per catch. It is not an official cricket award formula.
- Manual scoring means the admin enters innings totals and player statistics; it is not ball-by-ball automatic scoring.
- Head-to-head: both users must send /start first. Challenger sends tournament ID then opponent Telegram ID. Opponent receives Accept/Decline buttons. Accept creates a scheduled solo match. Admin can later update innings and add stats.

## 24/7 hosting (₹0 target)
There is no guarantee of unlimited, permanent, free 24/7 hosting. Free-tier availability, eligibility, capacity and policies can change.
- Try an eligible Oracle Cloud Always Free VM: https://www.oracle.com/cloud/free/
- A cloud VM can run this polling bot continuously using Python and a process manager such as systemd.
- Replit free workspaces may sleep or stop; do not assume they provide 24/7 uptime.
- This version uses SQLite in a local file (`arena_v3.db`). Keep backups. Before scaling to multiple bot instances or ephemeral hosting, migrate to persistent PostgreSQL.


## V3.1 Advanced admin dashboard and bot management
- `/dashboard` or Admin Panel -> Dashboard: counts for players, tournaments, teams, matches, pending approvals/challenges and recent tournaments.
- Bot Health: verifies bot API response and SQLite `PRAGMA quick_check`.
- User Management: displays the latest 20 registered users and Telegram IDs to admins only.
- Tournament Control: close and re-open tournaments. Closed tournaments reject new solo/team registrations and new head-to-head challenges. Existing fixtures and stats remain.
- Broadcast: preview first, then explicitly confirm before messaging registered users. Telegram users must have started the bot; blocked/deactivated accounts can fail delivery.
- Database Backup: sends a consistent SQLite backup file to the admin using SQLite's online backup API.
- Dashboard refresh and tournament shortcuts.

Admin access is controlled by the `ADMIN_IDS` environment variable. This version does not let admins promote other admins from Telegram; update `ADMIN_IDS` in your hosting Secrets to change administrators. Backups contain personal Telegram IDs; store them securely.

## V4 settings update (December 2026)
This package is based on the user's saved V3.1 Admin Dashboard project and adds the confirmed global GIF configuration:
- GIF scope is global: all groups share one event-GIF library.
- GIF editing is restricted to IDs listed in `ADMIN_IDS` (Bot Owner / configured admins). Group admins who are not in `ADMIN_IDS` cannot edit GIFs in this build.
- Events: `0`, `1`, `2`, `3`, `4`, `5`, `6`, `out`, `batsman`, `noball`, `wide`, `wicket`.
- GIF file IDs are stored in SQLite and survive restarts.
- Batting timer defaults are stored globally as 60 seconds; timeout rule is stored as `wicket`.

### GIF commands (admins only)
- `/gifsettings` — list GIF slots and setup instructions.
- `/setgif 6` — then send a Telegram animation in the same chat.
- `/viewgifs` — preview saved GIFs.
- `/resetgifs 6` — clear one slot.
- `/resetgifs all` — clear all GIF slots.
- `/cancel` — cancel a pending GIF upload.

### Important implementation boundary
The original V3.1 project is a tournament manager with manual innings score updates. It does not yet contain the real-time group/DM ball-by-ball gameplay engine. Therefore, this update persists the 60-second / automatic-wicket policy and provides GIF storage/admin commands, but does **not** claim to run an active batting countdown or award a timeout wicket during a live ball yet. That behavior must be connected when the live multiplayer innings engine (group batter actions + bowler DM) is implemented.

### Existing environment variables
- `BOT_TOKEN` — Telegram bot token.
- `ADMIN_IDS` — comma-separated numeric Telegram user IDs allowed to manage global GIFs and the admin dashboard.
- `DB_PATH` — optional SQLite path; keep the same path as the previous version to preserve existing data.


## V4.1 tournament and bowler timer policy (December 2026)

### Tournament operations
The tournament manager already supports creating SOLO / TEAM / MIXED tournaments, T5 / T10 / T20 / T30 formats, player and team registration, admin approvals, fixture creation, match schedules, points table, results, player statistics and admin tournament open/close controls. Admins can create fixtures through Admin Panel -> Create Match. Tournament matches are recorded in the tournament database and shown in fixtures.

### Bowler timer and penalty policy
- Bowling deadline: 60 seconds.
- At the deadline, the configured policy is a +6-run penalty to the batting side if the bowler has not submitted a delivery.
- Penalty modes: SOLO and TEAM only. It is not applied to 1v1 or other modes.
- `/bowlerpolicy` displays the saved policy.
- Settings are stored globally in SQLite and survive bot restarts.

### Important live-game limitation
This project remains the V3.1 tournament manager with manual innings score entry; it does not yet implement ball-by-ball group/DM gameplay, live bowler countdown reminders, or automatic penalty score updates. V4.1 stores the agreed 60-second / +6 / SOLO+TEAM policy so the live gameplay engine can use it. Do not advertise the timer penalty as live until that engine is implemented and tested.
