# Smart Albums for Immich

Albums in [Immich](https://immich.app) that fill themselves. You decide what belongs in an album
(a person, a place, a date range, a folder, or a combination such as "Anna **and** Ben, 2024"),
and Smart Albums keeps it up to date: new photos are added at every sync, and the people you share
with see them through their link.

<p>
  <img src="https://help.immich.happy-pc.ch/static/img/smart-albums/start-en.png" alt="Smart Albums start page" width="49%">
  <img src="https://help.immich.happy-pc.ch/static/img/smart-albums/alben-en.png" alt="List of smart albums" width="49%">
</p>

| Feature | In short |
|---|---|
| Smart albums | Person, place, period, folder or combination; AND, OR and "not"; exact or "add only" |
| Sharing | Share albums with contacts and groups, with link, password and expiry date; each of them gets one overview page with all their albums |
| Contacts and groups | One address book for the people you share with: people groups, relationships, notes, birthday, access and views, block a contact, requests for access |
| Personal homepage | Each contact can get one page with everything you share with them, and may make something from the photos |
| Upload areas | A link where guests hand in photos and videos; you check them and take them into an album or folder |
| ZIP downloads | Send a selection as one download link, with password, expiry date and without GPS data |
| Public gallery | Optional: chosen albums on a public page, by folder, as a timeline or as tiles |
| Folder structure | Browse an external library as a folder tree and create albums from folders |
| Tags and smart tags | Manage Immich tags as a tree; tag photos automatically by rules |
| Shared links | All shared links from Immich in one list: validity, password, deactivate, views |
| More | Link previews, e-mail to people, ntfy notifications, job monitor, log, statistics |

Full guide: **[Smart Albums help](https://help.immich.happy-pc.ch/en/smart-albums/overview)**

Smart Albums only talks to Immich through its API with your API key. It never touches your original files.

## Disclaimer

Smart Albums is provided by its author as is, without any warranty. If you use it, you take full
responsibility for it. Make a full backup of your photos before installing Smart Albums and before you
make an external library writable.

## How it was built

Smart Albums is vibe coded. The idea, the concept, the navigation and the design are mine (Roger).
I had Claude (an AI by Anthropic) carry it out and write the code, following my direction. I tested and reviewed
each version myself.

## Quick start

You need Docker Compose, a running Immich (with face recognition for person albums) and an
authenticator app on your phone for signing in.

### 1. API key

In Immich, go to **Account Settings › API Keys › New API Key**. The key acts for the user who owns it:
the albums belong to this user, and Smart Albums finds this user's photos and those of their partners.
Give it these permissions:

| Area | Permissions |
|---|---|
| People | `person.read`; `person.statistics` for the number of photos per person |
| Users | `user.read` |
| Search photos | `asset.read` |
| Albums | `album.create`, `album.read`, `album.update`, `album.delete` |
| Photos in albums | `albumAsset.create`, `albumAsset.delete` |
| Album users | `albumUser.create`, `albumUser.update`, `albumUser.delete` |
| Shared links | `sharedLink.read`, `sharedLink.create`, `sharedLink.update`, `sharedLink.delete` |
| Read tags | `tag.read` |
| Write tags, smart tags | `tag.create`, `tag.update`, `tag.delete`, `tag.asset` |
| Folder structure, type "Folder" | `folder.read`, `library.read` |
| ZIP downloads | `asset.download` (originals), `asset.view` (previews) |
| Upload areas | `asset.upload`, `asset.update`; `library.update` for the target "Folder" |

- Without `album.delete`, everything works except deleting the Immich album together with a smart album.
- Without the tag permissions the "Tags" tile is missing; with only `tag.read` you can view tags but not set them.
- If you replace the key later, the new one must belong to the same user. Otherwise the existing albums count as deleted.
- A missing permission shows up as HTTP 403 in the app.

### 2. Get the files

```bash
mkdir smart-albums && cd smart-albums
curl -LO https://raw.githubusercontent.com/rheckly/immich-smart-albums/main/compose.yaml
curl -L -o .env https://raw.githubusercontent.com/rheckly/immich-smart-albums/main/.env.example
```

### 3. Fill in `.env`

Only two values are required:

```ini
IMMICH_URL=http://192.0.2.10:2283     # Immich as the container reaches it (not localhost)
IMMICH_API_KEY=...                    # the key from step 1
```

If Immich runs in Docker on the same host, you can instead join its network: uncomment the two
`networks` blocks in `compose.yaml` and use `IMMICH_URL=http://immich_server:2283`.

Keep the key in `.env` or your password manager, never in the compose file or a chat.

### 4. Start

```bash
docker compose up -d
```

Open the admin at `http://<host>:8080`.

### 5. First sign-in

The first time, every page leads to **Set up sign-in**.

1. Get the setup code from the container log (the log line is in German):

   ```bash
   docker logs immich-smart-albums 2>&1 | grep Einrichtungscode
   ```

   The code changes with every restart; the last line counts.
2. Choose a user name and a password with at least 10 characters.
3. Scan the QR code with your authenticator app (TOTP, e.g. 1Password, Google or Microsoft Authenticator)
   and enter the 6-digit code. The app is required, also on your local network.

**Lost your phone or password?** Stop the container, delete `data/auth.json`, start it again and set up
sign-in anew with the new code from the log. `auth.json` holds the TOTP secret: keep `data/` private,
and in your backup.

Then create your first smart album: **New smart album** › name › selection › **Save**.
More in [First steps](https://help.immich.happy-pc.ch/en/smart-albums/first-steps).

## Ports and reverse proxy

One container runs three separate web servers:

| Port | What | Who opens it | Sign-in |
|---|---|---|---|
| 8080 | Admin | only you | password + authenticator code |
| 8081 | Overview pages (`/s/<code>`), personal homepages (`/p/…`), ZIP downloads (`/og/zip/…`), upload areas (`/og/up/…`) | the people you share with | none; only valid codes and links, lockout after failed tries, optional password |
| 8082 | Public gallery (optional) | everyone | none |

The public servers know none of the admin functions. Don't put port 8080 on the internet,
or only behind a reverse proxy with HTTPS and an access list.

To share with people outside your network, give ports 8081 and 8082 a public address with HTTPS,
for example:

| Host | Forward to |
|---|---|
| `links.example.com` | `http://<host>:8081` |
| `gallery.example.com` | `http://<host>:8082` |

Then set in `.env`:

```ini
OVERVIEW_URL=https://links.example.com
GALLERY_URL=https://gallery.example.com
IMMICH_PUBLIC_URL=https://photos.example.com   # Immich itself; shared album links point there
TRUSTED_PROXIES=172.18.0.1                     # your proxy's IP as the container sees it
```

`TRUSTED_PROXIES` lets the sign-in and code lockout see the real visitor's address from
`X-Real-IP` / `X-Forwarded-For`. Without it, all visitors look like the proxy.

ZIP downloads, upload areas and personal homepages use the address in `SHARE_URL`. If that host leads to Immich itself, let the
reverse proxy send the paths `/og/` and `/p/` to port 8081 and everything else to Immich. Uploads arrive in parts of 8 MB; the
proxy must let them through (in nginx: `client_max_body_size 10m;`).

## Upload areas and ZIP downloads

**Upload areas** collect photos and videos from others, for example after a party. You create an area with an
expiry date and, if you like, a password, and send the link or QR code. Guests enter their name, upload from the
browser and only see their own files. An interrupted upload continues where it stopped. Nothing reaches Immich until you take the files over:

- **Into an album:** Smart Albums uploads the files to Immich and adds them to the album.
- **Into a folder of your external library:** set `UPLOAD_FOLDER_MAP` and mount the library writable. Existing files are never overwritten.

On request, each photo gets the description "Hochgeladen von …" (German for "uploaded by") and the tag `Upload/<area>/<guest>`.

**ZIP downloads** pack a selection of photos into one file behind a link that is valid for 1, 7 or 30 days: originals or
smaller previews, optionally with a password, without GPS data and with neutral file names. Expired files are deleted automatically.

Both are stored in `./data`, so plan for the space: ZIP files until they expire, uploads until you take them over or delete them. The limits are in [All settings](#all-settings).

## Personal homepage

Every contact can have a page of their own with the albums you share with them, your greeting and a way to send you requests.
Open a contact, tab **Access**, to copy the link, open the page or send it by e-mail. The link contains a key, so treat it like
a password. **New link** makes the old one invalid.

What you need:

- `SHARE_URL` must reach port 8081 under the path `/p/`, see [above](#ports-and-reverse-proxy). Without it the link leads nowhere.
- `OWNER_NAME` is the name guests read, for example "Kim will look at your request". Empty = neutral texts without a name.
- E-mail (`SMTP_HOST`, `SMTP_FROM`) to send the link. Without it you copy the link and send it yourself.

**Make something from it.** Guests can choose photos from the albums you share with them and turn them into a puzzle, a collage or
a puzzle booklet. This only works together with other tools of the family (Puzzle, Collage, Fold-Image) in versions that
support it, and not all of these are published yet. Puzzle and Collage are connected as a kiosk: create it under **Kiosks** in the
administration and set `SMART_HUB_URL` and `SMART_HUB_KIOSK_API_KEY` in the kiosk. Fold-Image uses `SMART_HUB_API_KEY`. Smart Albums only offers what is connected and ready; without
these tools the page simply shows no such button. You can switch it off for each album when sharing.

## Photos in an external library

Smart Albums works with uploaded photos and with
[external libraries](https://immich.app/docs/features/libraries). Folder albums, the folder structure and the
gallery's albums need an external library. See
[Photos and folders](https://help.immich.happy-pc.ch/en/smart-albums/photos-and-folders).

**Tags on an external library:** Immich writes tags as an XMP sidecar (`photo.jpg.xmp`) next to the photo.
For that, Immich's own mount of the library must be writable (`:rw` instead of `:ro`), with permission to write
and delete files in it (Immich replaces an existing `.xmp` through a temporary file). Otherwise the tag is gone
again at the next library scan. Immich does not change the original photos.

> **Back up first:** make a full backup of your photos before you switch the mount to `:rw`, and keep it
> up to date.

## Optional features

Everything below is off until you set it. Empty means off.

| Feature | Set in `.env` | Notes |
|---|---|---|
| E-mail to people | `SMTP_HOST`, `SMTP_FROM`, optional `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_REPLY_TO` | Settings › E-mail says what is missing. The password is never shown or logged. |
| Phone notifications | `NTFY_URL` (full topic URL), `NTFY_TOKEN` | via [ntfy](https://ntfy.sh): a message when a job fails; can also be set under Jobs |
| Statistics | `UMAMI_URL`, `UMAMI_WEBSITE_ID` (admin), `UMAMI_LINKS_ID` (overview pages), `UMAMI_PUBLIC_ID` (gallery) | your own [Umami](https://umami.is) instance; overview pages report `/s/` only, never the code |
| Album Creator | `TRIGGER_URL`, `TRIGGER_API_KEY` | run a folder album creator from the admin and set its schedule, see [below](#album-creator-trigger) |
| Upload into folders | `UPLOAD_FOLDER_MAP`, a writable mount of the library | without it, upload areas offer only the target "Album" |
| Family of Immich tools | `FAMILY_ID`, `FAMILY_SECRET`, `FAMILY_COOKIE_DOMAIN`, `SMART_HUB_API_KEY`, mounts `/family` and `/family-state` | one menu and one login across several Immich tools on subdomains of the same domain; shared links, statistics, jobs and log of all tools in one place |
| Name on personal homepages | `OWNER_NAME` | empty = neutral texts without a name |
| Contacts for all tools | `SMART_HUB_API_KEY` (same value in every tool) | Settings › Sync contacts: switch each tool on and enter its internal address; Smart Albums keeps the address book, the others fetch it |

### Album Creator trigger

Tools such as [immich-folder-album-creator](https://github.com/Salvoxia/immich-folder-album-creator) turn
the folders of an external library into Immich albums. They run as their own container on a schedule and
have no web interface. Smart Albums can start such a tool and change its schedule from the admin,
so new folders become albums right after an import, without a shell.

For that, the tool needs a small HTTP trigger in front of it. Smart Albums sends JSON with the header
`X-API-Key: <TRIGGER_API_KEY>`. `mode` is `albums` (create albums only) or `full` (library scan, then albums):

| Call | Does |
|---|---|
| `POST /run?mode=<mode>` | start one run now |
| `GET /status` | `running`, `mode`, `phase`, `started`, `finished`, `result`, `schedule`, `log` (list of lines) |
| `POST /schedule` | body `{"minutes": 0-10080, "mode": "<mode>"}`; 0 = off. The trigger stores the schedule itself |

The trigger itself is not part of this project. Without `TRIGGER_URL` and `TRIGGER_API_KEY` this part of the admin is hidden.

Feature switches (default on): `SOURCES_ENABLED`, `TAGS_ENABLED`, `SMART_TAGS_ENABLED`. Set one to `off` to hide it.

## All settings

| Variable | Default | Meaning |
|---|---|---|
| `IMMICH_URL` | – (required) | Immich as the container reaches it |
| `IMMICH_API_KEY` | – (required) | API key, see [API key](#1-api-key) |
| `IMMICH_PUBLIC_URL` | `IMMICH_URL` | Immich as browsers reach it; links from the admin and shared album links |
| `SHARE_URL` | `IMMICH_PUBLIC_URL` | base of shared Immich links, if they run under a different host |
| `OVERVIEW_URL` | `SHARE_URL` | public address of the overview pages |
| `LINK_URL` | `http://localhost:8081` | how your reverse proxy reaches port 8081 |
| `GALLERY_URL` | `http://localhost:8082` | public address of the gallery |
| `IMMICH_LIBRARY` | empty | path of the external library as Immich sees it; top folders below it are the gallery's albums. Only needed without `library.read` |
| `SOURCE_PATHS` | empty | replacement if the key may not read libraries: `Name=/path,/path2;Name2=/path3` |
| `SYNC_INTERVAL_MIN` | `30` | minutes between automatic syncs (change it later under Jobs) |
| `STORE_PEOPLE_MIN` / `STORE_ALBUMS_MIN` | `60` / `60` | minutes between fetching people and albums from Immich into the local store (change it later under Jobs) |
| `TZ` | `UTC` | time zone, e.g. `Europe/Zurich` |
| `LOGIN_NAME` | empty | display name in the profile menu; empty = user name |
| `SESSION_HOURS` | `12` | sign in again after this many hours |
| `TRUSTED_PROXIES` | empty | reverse proxy IPs whose `X-Real-IP` / `X-Forwarded-For` count, comma-separated |
| `AUTH_SETUP_CODE` | random | fixed setup code instead of the one in the log (for automated setups only) |
| `CONTAINER_NAME` | `immich-smart-albums` | name shown in the hint on the setup page |
| `ZIP_MAX_GB` / `ZIP_TOTAL_GB` | `20` / `100` | largest single ZIP download / space for all of them |
| `UPLOAD_TOTAL_GB` | `100` | space for all upload areas together |
| `UPLOAD_FOLDER_MAP` | empty | `<library path in Immich>=<same folder in this container>`, e.g. `/mnt/photos=/photos` |
| `LINK_FAIL_LIMIT` / `LINK_FAIL_WINDOW` / `LINK_BLOCK_MIN` | `10` / `600` / `60` | lockout after invalid overview codes: tries, window in seconds, minutes blocked |
| `SMART_PORT` / `SMART_LINK_PORT` / `SMART_GALLERY_PORT` | `8080` / `8081` / `8082` | ports on the host (compose only) |
| `DATA_DIR` | `/data` | data folder in the container |

Optional features: see the [table above](#optional-features).

## Update

```bash
docker compose pull && docker compose up -d
```

Your albums, contacts and settings stay in `./data`. What changed: [CHANGELOG](app/CHANGELOG.md)
or **About** in the app's menu.

**From 1.3.0:** add the permission [`person.statistics`](#1-api-key) to your API key. For personal homepages, let your reverse proxy
send the path `/p/` to port 8081 and, if you like, set `OWNER_NAME`, see [Personal homepage](#personal-homepage).

**From 1.1.0:** if you use the family of Immich tools, rename `SHARES_API_KEY` to `SMART_HUB_API_KEY` in `.env` and take
the new `compose.yaml`. The old name no longer works. For upload areas and ZIP downloads, add the
[new permissions](#1-api-key) to your API key.

### People become contacts (from 1.3.0)

Contacts and people groups now live in one place, under **Contacts and groups**. People, groups and relationships you have kept
under "People" are transferred once, by you, using a checklist.

**Do I need to do anything?** Only if you already have people, people groups or old codes. In that case you see
"12 entries from “People” not transferred yet" at the top of that page. No notice means there is nothing to do. Until you
transfer, everything keeps working as before.

1. Open **Contacts and groups** and click **Check 12 entries** next to the notice.
2. Go through the list. Clear cases are ticked. Where it says "decide", choose **New contact**, **As a people group**,
   **To contact …** or **Do not transfer**. If details differ, pick the right one.
3. Click **Transfer** and confirm. Only ticked entries are transferred.
4. Finish open entries later. Running it again never creates duplicates.

Good to know:

- Old links, passwords and pictures stay as they are. If a contact already has an overview of its own, both links stay valid.
- Without an e-mail address or last name a contact is incomplete and stays in Smart Albums only. Complete new contacts go to your
  connected tools, if you have connected any.
- "People" is still there. A change there also appears on the contact, and vice versa.

**Backup.** Before every transfer a folder `backup-kontakte-YYYYMMDD-HHMMSS` is created automatically in the data folder
(`./data`, `/data` inside the container). If the backup cannot be created, nothing is transferred.

**Going back**

1. Stop the container: `docker compose stop`.
2. Copy the current data folder, to be safe.
3. Copy these files back from the backup folder: `persons.json`, `recipients.json`, `recipients_pics.json`, `person_groups.json`,
   `contact_smart.json`. If one of them is missing in the backup, it did not exist before: remove it from the data folder too.
4. Leave the `contacts` folder (the address book) as it is if other tools are connected. Otherwise those tools miss changes and
   show contacts twice. Only without connected tools: replace the `contacts` folder completely with the one from the backup. If
   you set `CONTACTS_DIR`, it is in that place.
5. Start the container: `docker compose up -d`. To run the previous version, set the image to `:1.2.0` in `compose.yaml` first.
   You can run the transfer again at any time.

What going back does not restore:

- If `contacts` stays, the transferred contacts and changed contact details stay too, here and in the connected tools. A new
  transfer suggests these contacts again by e-mail address instead of creating duplicates.
- Changes made to people and groups since the backup are lost.
- Links and their passwords are stored in Immich. A password you changed since the backup still applies to the links, but Smart
  Albums shows the old one: set it again for the person. A link sent since then keeps working, but its person is missing from
  the list.

## Development

No dependencies besides Python 3.12 (Pillow for link previews is optional). The tests run the app against
`tests/mock_immich.py`, a stand-in that behaves like Immich's server for search, album users and links:

```bash
python tests/test_app.py
python tests/test_en_texts.py
for t in family_settings family_status contacts contacthub contactimport contactsmart sharelinks zipdl hub jobs monitor peoplecache slowlog ownphotos homepage board; do python tests/test_$t.py; done
```

Run the app locally against the mock:

```bash
python tests/mock_immich.py 2283 &
IMMICH_URL=http://127.0.0.1:2283 IMMICH_API_KEY=test DATA_DIR=./data AUTH_SETUP_CODE=dev python app/app.py
```

Releases: a tag `vX.Y.Z` matching the top heading of `app/CHANGELOG.md` builds the image
`ghcr.io/rheckly/immich-smart-albums` and the GitHub release.

## License

[AGPL-3.0](LICENSE). Not affiliated with the Immich project.
