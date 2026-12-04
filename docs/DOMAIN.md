# RoomGrub — Domain Model

## What is RoomGrub?

RoomGrub is a shared-expense tracker for people living together (roommates). Members of a **Room** log grocery and expense purchases, choosing who each one is split between. The app keeps a running net balance per member, suggests who should pay whom, and lets an admin settle the room. Both a web app and an Android app consume the same backend.

For a visual walkthrough of the expense → split → balance flow, open [domain-overview.html](domain-overview.html).

---

## Core Entities

Table names are case-sensitive in Postgres — mixed-case names must be double-quoted in SQL (`"Users"`, `"Rooms"`, `"UserRooms"`, `"Spendings"`, `"SpendingSplits"`, `"RoomBalanceSummary"`, `"Invite"`). `notifications`, `fcm_tokens` and `refresh_tokens` are lower-case.

### Users
A person using the app. A `registered` user is created on first login (Google or Facebook); a `guest` by `POST /auth/guest` with only a name — see [AUTH.md](AUTH.md).

| Field      | Type      | Notes                                          |
|------------|-----------|------------------------------------------------|
| id         | bigint PK | Used as `sub` in the JWT and as FK everywhere new |
| uid        | varchar   | Stable UUID, generated on insert, never changes. Not exposed by the API |
| email      | varchar   | Unique, nullable (guests and placeholders will have none). Login matches users by it |
| name       | text      | Set from the provider at sign-up; editable by the user. A later login only fills it when empty |
| profile    | text      | Avatar URL. Set from the provider at sign-up; editable by the user (`avatar` in `PATCH /users/me`). A later login only fills it when empty. Several users may share one |
| type       | text      | `registered` / `guest` / `placeholder`. A guest has no email and can do everything a registered user can, and becomes `registered` by linking an account (`POST /auth/link`); `placeholder` is not created yet — see [GUEST_ACCESS.md](GUEST_ACCESS.md) |
| created_at | timestamp |                                                |

### Rooms
A shared household / group. Deliberately thin — member count and admin are **derived** from `UserRooms`, not stored.

| Field      | Type      | Notes                                    |
|------------|-----------|------------------------------------------|
| id         | bigint PK |                                          |
| uid        | varchar   | Stable UUID, generated on insert. Not exposed by the API |
| name       | text      | Nullable: set on create, renamed by an Admin. 1–50 chars after trimming. `null` for rooms created before names existed; clients show a fallback |
| created_at | timestamp |                                          |

API responses expose `name`, `members` (count of `UserRooms` rows) and the room's longest-standing Admin as `admin` (their email, or null), `admin_user_id` and `admin_name`. `GET /rooms` also returns `member_preview` per room: the first 4 members by join date as `{profile, label}`, where `label` is the member's name, or their email when the name is empty — just enough to draw avatars.

### UserRooms (membership)
Many-to-many join between Users ↔ Rooms with a role.

| Field     | Type      | Notes                   |
|-----------|-----------|-------------------------|
| id        | int PK    |                         |
| user_id   | int FK    | → Users.id              |
| room_id   | int FK    | → Rooms.id              |
| role      | text      | `Admin` or `Member`     |
| joined_at | timestamp |                         |

### Spendings (Expenses)
A purchase entry paid by one member.

| Field      | Type      | Notes                                               |
|------------|-----------|-----------------------------------------------------|
| id         | bigint PK |                                                     |
| room       | bigint FK | → Rooms.id                                          |
| user_id    | bigint FK | → Users.id — the payer                              |
| user       | text      | Payer's email. Legacy and nullable: still written when the payer has an email, never read — the payer is `user_id` |
| material   | text      | Item / description                                  |
| money      | bigint    | Amount spent                                        |
| created_at | timestamp | Defaults to NOW; the client may supply it           |
| settled    | bool      | NULL / false = pending, true = settled              |
| settled_at | timestamp | Set when settled. NULL on some expenses settled before this column existed — `settled` is the source of truth |

### SpendingSplits
Per-participant share of one expense. A row's existence **is** the participation record. `net` (a member's balance contribution from this expense) is **not stored**; it is computed as `amount_paid - amount_owed`.

| Field       | Type          | Notes                                                 |
|-------------|---------------|-------------------------------------------------------|
| id          | bigint PK     |                                                       |
| spending_id | bigint FK     | → Spendings.id, `ON DELETE CASCADE`                   |
| user_id     | bigint FK     | → Users.id, `ON DELETE CASCADE`                       |
| amount_paid | numeric(10,2) | Non-zero only on the payer's row (= Spendings.money)  |
| amount_owed | numeric(10,2) | Even split: `round(money / participant_count, 2)`     |
| created_at  | timestamp     |                                                       |

Unique on `(spending_id, user_id)`.

- Created with an explicit `participant_user_ids` list → only those members get a row.
- Created without one → every current room member gets a row.
- The payer must be among the participants, so the payer's row always records the payment (`amount_paid = money`). Expenses created before this rule may have no payer row; they can't get a money-only edit until `participant_user_ids` including the payer is sent.
- Existing rows were backfilled only for expenses that were still unsettled at migration time; older settled expenses have no splits.

### RoomBalanceSummary
A member's running net position in a room, kept as a **historical ledger**: one **active** row per `(room, user)` plus any number of **closed** rows from past settle-alls. This is what `GET /splits` and settle-all verification read.

| Field          | Type          | Notes                                                        |
|----------------|---------------|--------------------------------------------------------------|
| id             | bigint PK     |                                                              |
| room_id        | bigint FK     | → Rooms.id, `ON DELETE CASCADE`                              |
| user_id        | bigint FK     | → Users.id, `ON DELETE CASCADE`                              |
| pending_amount | numeric(10,2) | Signed net: positive = owed to them, negative = they owe     |
| settled_at     | timestamp     | NULL = active row; set = closed settlement record            |
| updated_at     | timestamp     | Refreshed whenever the active row changes                    |

At most one row per `(room_id, user_id)` may have `settled_at IS NULL` (partial unique index `uq_room_balance_summary_active`).

- **Expense add / edit / delete** shifts the active row's `pending_amount` by the member's `net` for that expense, in the same transaction. The active row is created on demand.
- **Settle-all** stamps `settled_at = now()` on every active row in the room, freezing "this much was owed, settled at this time", then opens a fresh active row at `0` for every current member.
- "Who pays whom" is **not persisted** — it is computed on read from the active rows by greedy debt simplification (largest debtor pays largest creditor, repeat).

### Invite
One-time invite link to join a room.

| Field      | Type      | Notes                                           |
|------------|-----------|-------------------------------------------------|
| id         | bigint PK |                                                 |
| room       | bigint FK | → Rooms.id                                      |
| invited_by | int FK    | → Users.id                                      |
| token      | uuid      | Unique, used in the share URL                   |
| status     | text      | `pending` / `accepted` / `rejected` / `expired` |
| created_at | timestamp |                                                 |
| updated_at | timestamp |                                                 |

Invite expires after **7 days**.

### notifications (activity log) — routes currently unmounted
Room activity log. The table and code exist, but its router is not registered in `main.py`, so nothing writes to it today.

| Field         | Type      | Notes                                                              |
|---------------|-----------|--------------------------------------------------------------------|
| id            | int PK    |                                                                    |
| room_id       | int FK    | → Rooms.id                                                         |
| triggered_by  | int FK    | → Users.id                                                         |
| activity_type | varchar   | `payment` / `grocery` / `expense` / `member_join` / `member_leave` |
| title         | varchar   |                                                                    |
| message       | text      |                                                                    |
| data          | jsonb     | Extra metadata                                                     |
| created_at    | timestamp |                                                                    |

### fcm_tokens
A Firebase Cloud Messaging device token belonging to a user. Not room-scoped — one device receives pushes for all of its user's rooms.

| Field      | Type        | Notes                                       |
|------------|-------------|---------------------------------------------|
| id         | bigint PK   |                                             |
| user_id    | bigint FK   | → Users.id, `ON DELETE CASCADE`             |
| fcm_token  | text        | Unique                                      |
| platform   | varchar(20) | Defaults to `android`                       |
| created_at | timestamp   |                                             |
| updated_at | timestamp   |                                             |

Registering a token that already exists re-assigns it to the calling user (a second account logging in on the same device takes the token over).

### refresh_tokens
One row per issued refresh token (migration `20261005120000`; flow in [AUTH.md](AUTH.md)). A login starts a new *family* (one per device session); each refresh spends the presented token and adds the next one to the same family.

| Field      | Type             | Notes                                                        |
|------------|------------------|--------------------------------------------------------------|
| id         | bigint PK        |                                                              |
| user_id    | bigint FK        | → Users.id, `ON DELETE CASCADE`                              |
| token_hash | text             | Unique. SHA-256 hex of the token; the raw token is never stored |
| family_id  | uuid             | Shared by every rotation of one login                        |
| expires_at | timestamptz      | Issue time + `REFRESH_TOKEN_EXPIRY_DAYS`                     |
| used_at    | timestamptz null | Set when the token is rotated                                |
| revoked_at | timestamptz null | Set by logout or reuse detection                             |
| created_at | timestamptz      |                                                              |

A token is normally valid when `used_at` and `revoked_at` are null and `expires_at` is in the future; a spent token presented within the 30-second grace window is also accepted as a concurrent retry. Presenting a spent token more than 30 seconds after it was used revokes its whole family.

### Removed
- `balance` (settlement/contribution ledger) — dropped in migration `20260718165615`; replaced by `Spendings.settled_at` and `RoomBalanceSummary`.
- `push_subscriptions` (Web Push / VAPID) — dropped in migration `20260903083333`; replaced by `fcm_tokens`.
- `SpendingParticipants` — still created by the baseline migration but never read or written; superseded by `SpendingSplits`.

---

## Business Rules

### Roles
- A room's creator becomes its first `Admin`. A room can have more than one Admin.
- An Admin cannot demote themselves, cannot remove themselves, and cannot exit the room — exiting is only open to non-admins.
- Only Admins can: add expenses for others, edit or delete other people's expenses, change member roles, remove members, create invite links, settle the room, rename the room, delete the room.
- Any member can add an expense they paid for, edit or delete their own unsettled expenses (see below), and read everything in the room.

### Profile (name and avatar)
- Any signed-in user can edit their own `name` (`PATCH /users/me`) and avatar (`/users/me/avatar`). Nobody can edit another user's profile.
- `name`: 1–50 characters after trimming; it can't be removed.
- Avatar: an image the user uploads to Cloudflare R2; `Users.profile` stores its public URL. A client can never set `profile` to a URL of its choosing:
  1. `POST /users/me/avatar/upload-url` `{mime_type, size}`: JPEG, PNG or WebP, at most 2 MB. Returns a presigned PUT URL for a new key `tmp/avatars/{user_id}/<uuid>.<ext>`, valid 5 minutes, with the type and size signed in, so R2 rejects any other upload.
  2. The client PUTs the bytes straight to R2.
  3. `POST /users/me/avatar/confirm` `{upload_key}`: the key must be the caller's own `tmp/avatars/{user_id}/` key, and the uploaded object must exist with the signed type and at most 2 MB, else `400`. The object is copied to `avatars/{user_id}/<uuid>.<ext>` (cached as immutable) and `profile` points at it.
  - Unconfirmed uploads stay in `tmp/`, which an R2 lifecycle rule empties after a day.
  - Replacing or removing (`DELETE /users/me/avatar`) an avatar deletes the old object, best-effort, after the response. Provider photos (Google / Facebook URLs) are never deleted; they aren't ours.
- Login never overwrites an edited profile: the provider's name and photo only fill values that are empty. So a user who removes their avatar gets the provider photo back on their next login.
- Edits show up everywhere the user appears (members, splits, room previews), since those read `Users` directly.

### Linking a guest to an account
- `POST /auth/link` (guests only) signs a guest in with Google/Facebook and keeps its data. If no user has the provider's email, the guest becomes a `registered` user in place (same id). Otherwise the guest is merged into that user. Full flow in [AUTH.md](AUTH.md).

### Merging users
`users_services.merge_user_into(conn, source_id, target_id, redis_client)` moves everything a user owns to another user and deletes the source, in the request's transaction. Phase F links use it today; Phase E placeholder claims will reuse it.
1. Lock the source's refresh-token families, then both `Users` rows in ascending id order (source `FOR UPDATE`, since it is deleted; target `FOR NO KEY UPDATE`, which doesn't block the target's own refreshes).
2. **If both users are members of any of the same rooms, refuse** (`MergeConflictError` → 409). v1 doesn't combine two memberships: `SpendingSplits` is unique on `(spending_id, user_id)` and there is one active `RoomBalanceSummary` row per member.
3. Move to the target: `UserRooms` (role kept), `Spendings.user_id` (and `"user"` = the target's email), `SpendingSplits`, `RoomBalanceSummary` (active and closed rows), `Invite.invited_by`, `notifications.triggered_by` and `fcm_tokens`.
4. Delete the source; its `refresh_tokens` go with it. The unused `SpendingParticipants` table is not moved (its rows cascade).
5. Invalidate `auth:user` for both users and `access:{user}:{room}` for both, for every room moved.
6. The source's R2 avatar, if any, is deleted best-effort after the response. The target keeps its own name and avatar.

### Adding an expense
1. `money` must be greater than 0.
2. Resolve participants: the given `participant_user_ids` (each must be a member of the room and the list must include the payer, otherwise 400), or all current members if omitted.
3. Insert the `Spendings` row.
4. Write one `SpendingSplits` row per participant: `amount_owed = round(money / n, 2)`; `amount_paid = money` on the payer's row, `0` elsewhere.
5. Shift each participant's active `RoomBalanceSummary.pending_amount` by `amount_paid - amount_owed`.
6. Send a push to every participant except the person who added it (best-effort — see ARCHITECTURE.md).

"Add for member" (Admin) is the same flow with another member as the payer; the admin who entered it is the one excluded from the push.

Because each share is rounded to 2 decimals, the shares of an expense may not sum exactly to `money` (100 ÷ 3 → 3 × 33.33), leaving up to a few cents of drift in the room's balances.

### Editing and deleting an expense (Admin or owner)
- Allowed for any Admin, and for the expense's **owner** — its payer, `Spendings.user_id` (so a member owns an expense an Admin added for them). Anyone else gets `403`. Owners can change everything an Admin can, participants included.
- Only **unsettled** expenses can be changed. Editing or deleting a settled one returns `409`: its splits were already paid out by a settle-all, so reversing them would corrupt the current balances.
- The payer must still be a room member. If they have left, editing or deleting returns `400`: both reverse the splits, which would move a departed payer's balance. Exit/remove rules make this reachable only for older data.
- Editable fields: `material`, `money`, `created_at`, `participant_user_ids`. The payer is always `Spendings.user_id` and can't be changed: any other field in the body, such as `user_id`, is rejected with `422`.
- Changing `money` and/or `participant_user_ids` reverses the old splits and balance shifts, then re-applies them. The new amount is used, and the new participants if sent, otherwise the existing split's members exactly as they are. A money-only edit on an expense whose split doesn't include the payer returns `400`.
- `participant_user_ids` on edit must be non-empty, all current room members, and must include the payer; otherwise `400`. Unlike creation, an empty list does not mean "everyone".
- Changing only `material` / `created_at` leaves splits untouched.
- Deleting reverses the balance shifts and removes the expense; its splits go with it.

### Balances — two different "pending" numbers
The API uses `pending_amount` for two distinct things:

| Where | Meaning |
|-------|---------|
| `GET /splits` → `members[].pending_amount`, settle-all verification | **Net balance** — the member's active `RoomBalanceSummary` row. Signed: positive = the room owes them, negative = they owe. |
| `GET /rooms/{id}` → `pending_amount`, `GET /splits` → `total_pending` | **Unsettled spend** in the room — `SUM(money)` over expenses with `settled IS NOT TRUE`. Never negative. |
| `GET /rooms/{id}/dashboard` → `members[].pending_amount`, `GET /members/{user_id}` → `pending_amount`, `GET /splits` → `members[].unsettled_spent` | **Unsettled spend paid by that member.** Never negative. |

`total_spent` (room summary, member detail, `GET /splits` top level and `members[]`) is `SUM(money)` over all expenses, settled or not — for a member, the ones they paid (`Spendings.user_id`).

`GET /splits` also returns, per member, `unsettled_share` — the sum of their `SpendingSplits.amount_owed` over unsettled expenses — and, for the room, `unsettled_count` and `last_settled_at` (the latest `RoomBalanceSummary.settled_at`, i.e. the last settle-all). It lists **every current member** (zeros when they have no active balance row) plus anyone who left the room with a non-zero active balance (`role: null`). `?include_expenses=false` returns `unsettled_expenses: []` for clients that only need the totals.

### Suggested settlements
`GET /splits` returns `settlements[]` — `{from_user_id, from_user_email, to_user_id, to_user_email, amount}` transfers that would zero the active balances. Balances within `0.01` of zero are ignored. These are suggestions for display; nothing is stored.

### Settle-all (Admin)
1. The client sends the balances it is showing: `members[] {user_id, pending_amount}`. Older clients send `user_email` instead of `user_id`, which is still accepted; one of the two is required (422).
2. For each one, the server compares against the active `RoomBalanceSummary` row. A difference greater than **0.01** rejects the request with 400 — the client is looking at stale data.
3. Close every active `RoomBalanceSummary` row in the room (`settled_at = now()`).
4. Open a fresh active row at `0` for every current member.
5. Mark every unsettled expense in the room `settled = true, settled_at = now()`.
6. Publish an `expense_split` event with the pre-settle summary (drives the settlement email).

Settlement is all-or-nothing per room: there is no single-member settle, no partial or filtered settle, and no "contribute" (lump-sum credit). Past settlements are the closed `RoomBalanceSummary` rows; there is no endpoint that lists them yet.

### Leaving and removing members
- A member cannot exit, and an Admin cannot remove a member, while that member has a `SpendingSplits` row on any unsettled expense in the room — even if their net balance is zero. Settle the room first.
- Why not just a zero net balance: unsettled expenses can still be edited or deleted, and that reverses and rebuilds their splits. If a member in the split had left, the rebuild would drop a departed payer's credit or move a departed member's balance. Settled expenses can't be changed, so after a settle-all nothing can touch a departed member's balance.
- This also guarantees a zero net balance: a balance only moves through unsettled expenses the member is in, and settle-all zeroes it while settling every expense.
- Removing a membership does not touch the member's expenses or splits.

### Room Deletion (Admin)
- Blocked if **any** unsettled expenses remain.
- Delete order: `Spendings` → `Invite` → `notifications` → `UserRooms` → `Rooms`. `SpendingSplits` rows go with their `Spendings`, and `RoomBalanceSummary` rows (including history) go with the `Rooms` row, via `ON DELETE CASCADE`.

### Invite Flow
1. Admin calls `POST /rooms/{room_id}/invites` → returns a UUID token.
2. The client builds the share URL from the token (`/invite/{token}` in the web app).
3. Recipient: `GET /invites/{token}` to validate (public — works before sign-in), `POST /invites/{token}/accept` to join.
4. Token expires 7 days after creation. Expiry is checked at validate and accept time; an expired invite is marked `expired` and returns 410, as does any invite that is no longer `pending`.
5. Accept is idempotent — an existing member gets a success response and no duplicate membership.

### Side effects
| Trigger | Effect |
|---------|--------|
| First login | `welcome` event → `rg:emails` stream |
| Expense added | FCM push to the other participants |
| Settle-all | `expense_split` event → `rg:emails` stream |

All of these are best-effort and never fail the request.

---

## Planned: guest access

Not built yet. The design is in [GUEST_ACCESS.md](GUEST_ACCESS.md). What it changes in this domain:

- **Users.type** gains `guest` (signs up with only a name and gets RoomGrub tokens) and `placeholder` (a friend an Admin adds to one room by name; can't sign in until claimed) rows. The column, nullable `email` and `user_id`-based payer lookups are already in place (Phase A).
- **room_share_links** (new): a reusable, revocable join link per room, alongside the single-use `Invite`.
- **Merging users**: claiming a placeholder through a share link, or linking a guest to an existing account, moves the source user's memberships, expenses, splits and balances to the target. Refused if both are members of the same room.

---

## Relationships Diagram (simplified)

```
Users ──< UserRooms >── Rooms
Users ──< Spendings >── Rooms                (payer: user_id; legacy email in "user", unread)
Spendings ──< SpendingSplits >── Users       (participants + share, per expense)
Users ──< RoomBalanceSummary >── Rooms       (one active row + N closed rows per member per room)
Users ──< Invite    >── Rooms                (invited_by)
Users ──< fcm_tokens                         (one row per device)
Users ──< refresh_tokens                     (one family per device session)
Rooms ──< notifications                      (activity log, unmounted)
```
