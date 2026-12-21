# Changelog

Newest version first. The app reads its version from the first heading.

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
