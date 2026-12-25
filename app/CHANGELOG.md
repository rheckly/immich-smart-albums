# Changelog

Newest version first. The app reads its version from the first heading.

## 1.4.0 – 2026-12-25
**Before you update:** add the permission `person.statistics` to your Immich API key, it is needed for the number of photos per
person. Everything else is optional, and your links, passwords and shared albums stay as they are.

**Step by step**
1. In Immich, open the API key and add `person.statistics`.
2. Update as usual: `docker compose pull && docker compose up -d`.
3. Only for personal homepages: if `SHARE_URL` leads to Immich itself, let your reverse proxy send the path `/p/` to port 8081, as
   for `/og/`. Without it the links to the homepages do not open.
4. If you like, take the new line `OWNER_NAME` from `compose.yaml` and set it in `.env`: guests then read your name on their homepage,
   for example "Kim will look at your request". Without it the texts are neutral.

**Works only together with other tools:** "Make something from it" needs Puzzle, Collage or Fold-Image in a version that supports it,
and not all of these versions are published yet. Puzzle and Collage are connected as a kiosk ("Kiosks" in the administration; the
kiosk then needs `SMART_HUB_URL` and `SMART_HUB_KIOSK_API_KEY`), Fold-Image uses `SMART_HUB_API_KEY`. Until then the page shows no
such button, and everything else works without them.

**Backup and going back:** make a copy of the data folder before you update. To go back, stop the container, put the copy back and set
the image to `:1.3.0` in `compose.yaml`.

- `NEW` **Personal homepage:** every contact can have a page of their own with shared albums, invitations, your greeting and
  requests. Copy, open or e-mail the link in the contact's "Access" tab. "New link" makes the old one invalid. Sending by
  e-mail needs the e-mail settings; otherwise the app says what is missing.
- `NEW` **Make something from it:** guests choose photos from the albums shared with them and turn them into a puzzle or a collage, or
  request a puzzle booklet, which is only made after you agree. You can switch this off for each album. Puzzle and Collage
  receive neither the name nor the album.
- `NEW` **Your name in the texts:** `OWNER_NAME` sets the name guests read on their homepage.
- `NEW` **Share with contacts and groups:** you now choose contacts and groups everywhere, including those you have not shared
  anything with yet. "All contacts" is a group of its own that also includes future contacts.
- `NEW` **Smart albums of the type "People group":** albums with two or more people, and a filter by type in every album list.
- `NEW` The album overview of a contact also shows the albums of their groups; the overview of a group lists its members.
- `NEW` Contact, tab "Shared": links from other connected tools too, with their views in the statistics.
- `NEW` Turn a contact into a people group; albums, links, password and access stay.
- `NEW` **Faster lists:** people and albums come from a local store that is refreshed every hour. The page shows how old it is, has a
  "Sync now" button and keeps working when Immich is not reachable.
- `NEW` Log: slow requests to Immich and slow pages are listed with their duration, without names or search texts.
- `CHG` Members, photo selection and access of groups are simpler: to give a group photos, share a smart album with it.
- `CHG` Profile pictures are chosen from the photos you share with the contact.
- `CHG` Blocked contacts can no longer open their album overview either.
- `FIX` Upload areas: taking photos into an existing album also works with Immich 3.
- `FIX` New or changed albums no longer disappear from the lists until the next run.
- `FIX` Sharing: a contact with several codes no longer gets the same link twice.

## 1.3.0 – 2026-12-23
**Before you update:** People become contacts. If you already use "People", you transfer your people, groups and relationships
once yourself, with a checklist. Nothing happens on its own, and until then everything keeps working as before.

**Step by step**

1. Update as usual: `docker compose pull && docker compose up -d`.
2. Open "Contacts and groups". If there is something to transfer, the notice "12 entries from “People” not transferred yet" is at the top.
   No notice means there is nothing to do.
3. Click "Check 12 entries" and go through the list. Clear cases are ticked. Where it says "decide", choose "New contact",
   "As a people group", "To contact …" or "Do not transfer". If details differ, pick the right one.
4. Click "Transfer" and confirm. Only ticked entries are transferred. You can finish open entries later, running it again never
   creates duplicates.

**Backup and going back:** before every transfer the app creates a folder `backup-kontakte-YYYYMMDD-HHMMSS` in your data folder.
If the backup cannot be created, nothing is transferred. How to go back, and what going back does not restore:
[README, People become contacts](https://github.com/rheckly/immich-smart-albums#people-become-contacts-from-130).

Links, passwords and pictures you already shared stay as they are.

- `NEW` **Contacts and groups:** people, people groups and relationships in one place, with search, filters and actions for several
  contacts at once. "People" is still there and shows the same data.
- `NEW` **Transfer from "People":** a checklist with a suggestion for every entry, an automatic backup before each transfer, and
  "As a people group" for people who are really a group.
- `NEW` **People groups made of contacts:** with their own picture, shared albums, and a formula for choosing photos. You can also
  use them in smart albums.
- `NEW` **Access:** every contact and every group has an album overview page from the start. For each page you see its status, copy
  or e-mail the link, set how long it is valid, turn it off or create a new link.
- `NEW` **Views per contact:** when a contact last opened something, and what, filtered by type and date.
- `NEW` ZIP downloads and upload areas can be assigned to a contact or a group. Without that they stay anonymous as before.
- `NEW` Contacts: relationships, an optional display name, a password filter, and only the first name is required. Without an e-mail address or
  last name a contact stays in Smart Albums and is not synced to other tools.
- `CHG` Panels: buttons in the footer have the same width, "Delete" is always on the left and "Done" on the right.
- `CHG` Sharing: one main button at the bottom. It says "Create links" while something is selected, otherwise "Done", so a selection
  no longer gets lost.
- `FIX` Sharing: creating links is much faster, also with several albums and contacts. With many albums it could end with error 504.
  If no answer arrives, the app now says so and reloads until the new links are there.
- `FIX` Cancel, close, "Done", Esc, save and the browser's back button lead back to the place where you opened the panel.
- `FIX` An album with several links to the same contact counts only once in the list.
- `LNG` English: missing texts added for upload areas, ZIP downloads from a search and people.

## 1.2.0 – 2026-12-21
**Before you update:** `SHARES_API_KEY` is now called `SMART_HUB_API_KEY` (only for the family of Immich tools); the old name no
longer works. ZIP downloads and upload areas need additional API key permissions, see the README.

- `NEW` **Upload areas:** guests hand in photos and videos through a link or QR code, with expiry date and optional password.
  You check the files and take them into an album or a folder of your external library. Interrupted uploads continue.
- `NEW` **ZIP downloads:** send a selection as one download link, as originals or previews, with password and expiry date,
  optionally without GPS data and with neutral file names.
- `NEW` **Contacts:** one address book for the people you share with, with notes and birthday. Requests for access from the
  other tools of the family arrive in the same place, and one switch blocks a contact.
- `NEW` **Sync contacts:** other Immich tools of the family can use the same address book. Each tool has its own switch and
  a connection test in the settings.
- `NEW` **Job monitor:** running and finished jobs of all tools in one place.
- `NEW` Smart albums: create an album from a search, build rules as a formula, person groups, and rules by camera, rating,
  favorite and media type.
- `NEW` Search in the folder tree.
- `CHG` Settings, jobs, log and statistics are now together under Administration.
- `CHG` Shared links, statistics and log cover all tools of the family.
- `CHG` "Recipients" are now called "People".
- `CHG` One key, `SMART_HUB_API_KEY`, for everything the tools exchange.

## 1.1.0 – 2026-11-28
- `NEW` First public release.
  Smart albums by person, place, period, folder and combination; recipients with their own overview page;
  shared links; folder structure; tags and smart tags; optional public gallery, e-mail, ntfy, Umami,
  Album Creator and family of Immich tools.
- `NEW` Docker image `ghcr.io/rheckly/immich-smart-albums` with Pillow for link previews built in.
