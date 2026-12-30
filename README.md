# trakt-to-simkl

Move your Trakt watch history, ratings and watchlist to Simkl using Trakt's data export (ZIP).

One Python file, no dependencies.

> Unofficial and not affiliated with Trakt or Simkl.

## What it moves

| From Trakt | To Simkl |
|---|---|
| Watched movies | Watched, with the latest watch date |
| Watched episodes | Each episode, with its latest watch date |
| Movie and show ratings | Ratings |
| Watchlist | Plan to watch, except titles you have already started |

**Not moved:** repeat plays, episode ratings, comments and custom lists. Keep your Trakt ZIP, as it is the only full record of those.

## Before you start

- Request your data export in Trakt's settings and download the ZIP. Don't unpack it.
- Create an app at https://simkl.com/settings/developer/ and choose **TV, devices & command line**. Copy its `client_id`.
- Check whether Simkl currently limits imports for your plan. Ask their support if you are unsure whether a personal API import is OK, and follow [their API rules](https://api.simkl.org/api-rules).

## Usage

```sh
python3 trakt_to_simkl.py login                  # opens a link for you to approve
python3 trakt_to_simkl.py dry-run export.zip     # shows the totals, sends nothing
python3 trakt_to_simkl.py test export.zip        # sends a few titles so you can check them
python3 trakt_to_simkl.py import export.zip      # sends everything
python3 trakt_to_simkl.py verify export.zip      # compares Simkl with the export
python3 trakt_to_simkl.py logout                 # revokes access when you are done
```

`changes` shows what was added, removed or changed in Simkl since you last ran it. This is useful if another app also writes to your account.

`test` and `import` ask you to type `yes` before sending anything. The import is meant for an empty or new Simkl library: it adds titles and never removes any, but it could change titles you already have.

## Good to know

- Simkl may number some episodes differently or file them as specials. `verify` lists these, and they are not always errors.
- Shows that are still running stay on "watching", even if you are caught up.
- The login lasts 7 days. Run `login` again if Simkl says it is no longer valid.

## Your data

- Your login and a snapshot of your library are stored in `~/.config/trakt-to-simkl`, readable only by you.
- Data is sent only to `api.simkl.com`.
- **Never share your Trakt ZIP or `token.json`.** The ZIP includes your watch history and account settings.

## Tests

```sh
python3 -m unittest
```

The tests use made-up data and run offline.

## Related

[stremio-reset](https://github.com/JKawmi/stremio-reset): clear Stremio watch history or empty the library.

## License

[MIT](LICENSE)
