# APO Concert Companion

English · [中文](README.zh-CN.md)

![A concert page on the site](assets/site.png)

Listening preparation for Auckland Philharmonia (APO) concerts. Each concert has one page: the programme, which recording was chosen for each work and why, research notes, and a listening guide written against that recording. In English and Chinese; switch at the top of the page.

- **See it live**: <https://concert-master-theta.vercel.app/?lang=en>
- **Your own orchestra**: four settings, no code. See [Use it for your orchestra](#use-it-for-your-orchestra)
- **WeChat account**: 鱼头烤玉米 (in Chinese; articles are listed below)

## What is in here

- 31 concerts: 9 in 2026 and 22 in 2027. 30 of them have research notes and a listening guide. The orchestra has not yet announced the pieces for the other one, the Joe Hisaishi concert in August 2027.
- The same 30 have a Spotify playlist. The program built 22 of them. I made the other eight by hand, and their recordings may differ from the ones in the guide.
- The program that produced all this. It reads the orchestra's concert pages, has a model search reviews, pick recordings and write the notes, then builds the Spotify playlist and checks it track by track.

The notes, guides and recording choices are written by AI, with sources listed. The recordings are picked from what critics wrote, not by listening.

My discussions with ChatGPT and my own notes after concerts are not included. The code that saves discussions is here for you to use on your own.

## Run it on your computer

Python 3.11 or newer. In the cloned folder:

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/cm serve
```

Open <http://127.0.0.1:8787>. Press Ctrl-C to stop.

It has only been run on a Mac. On Windows, replace `.venv/bin/` with `.venv\Scripts\`; that is untested.

For a static copy you can host anywhere, run `.venv/bin/cm site` and look in `local/site/`.

## Use it for your orchestra

Settings only, no code. Tried on 24 December 2026 with four American orchestras: Houston, Oregon, New York and Detroit.

After the install above:

```bash
.venv/bin/cm new-orchestra \
  --name "Houston Symphony" --timezone America/Chicago \
  --listing "https://houstonsymphony.org/performance-calendar/" \
  --concert "https://houstonsymphony.org/performance/tchaikovskys-symphony-no-6/"
.venv/bin/cm check-site
```

The four settings, from the orchestra's website:

1. the orchestra's name
2. its [time zone](https://data.iana.org/time-zones/tzdb/zone1970.tab)
3. the page that lists its concerts
4. the address of any one concert

`new-orchestra` writes them to `orchestra.toml`, moves my concerts to `local/previous-orchestra/`, and puts your orchestra's name on the page. `check-site` opens the listing and three concerts and says in plain words whether they can be read. It uses no model and no key. The two commands took 5 to 8 seconds for each of the four orchestras.

With a model connected (next section, steps 1 and 2), read three concerts:

```bash
.venv/bin/cm monitor --limit 3
.venv/bin/cm serve
```

`.venv/bin/cm monitor` reads the whole season, about 35 seconds a concert. Research notes, recordings and playlists use the commands in the next section; the research notes for one Houston concert took 10 minutes.

Everything else in `orchestra.toml` is optional and explained there: which series to follow, the hall, a Chinese name, the month your season starts.

### If the site cannot be read

- **The site turns programs away** (`check-site` says 403, 406 or "waiting room"), **or it fills in the dates in the browser** (New York and Detroit do). Open the concert in your browser, save the page as a file, and read that: `.venv/bin/cm monitor --url "https://…the concert's address…" --page saved.html`. One page at a time.
- **The listing shows no concerts to a program.** Try the season page or a series page instead of the calendar. Or put the concert addresses in `explicit_urls` in `orchestra.toml`.

Three orchestras whose calendar page did not work, and what `check-site` could read on 24 December 2026:

- **Boston**: give the season page, `https://www.bso.org/seasons/2026-27-bso-season`. 44 concerts listed.
- **Chicago**: give `https://chicagosymphony.org/concerts-tickets/on-stage/chicago-symphony-orchestra/`. The old `cso.org` address is refused. That page lists only the next concerts, 8 on that day.
- **Los Angeles**: give the season page, `https://www.laphil.com/campaigns/walt-disney-concert-hall-202627`, and copy a concert's address from a link on it (one that starts with `https://laphil.mybasker.com/events/instances/`; the others there are festival pages). 12 concerts listed, not the whole season. Add others in `explicit_urls`.

For each, the three concerts it opened were readable. Later steps were not tried.

San Francisco sent programs to a waiting room, Minnesota answered 403, Atlanta 406, and Pittsburgh's concert pages 403. For those four there is the saved page, not tried.

### What stays as it is

- The page is in English and Chinese. Another language means editing the page.
- A concert given on several dates is one entry, shown on its first date. To follow another date, set it under `[performance_preferences]`.
- The part that hands material to an article writer is written for my own Chinese articles.

## Connect your own Spotify and model

For picking recordings, writing the notes and building playlists.

1. `cp config.example.toml config.toml`, then edit `config.toml`. Git ignores this file.
2. **Model**: set `backend` under `[llm]`. `claude_cli` uses Claude Code, `codex` uses the Codex CLI, `anthropic_api` uses an API key.
3. **Spotify**: an app from the [developer dashboard](https://developer.spotify.com/dashboard), redirect URI `http://127.0.0.1:8888/callback`. Spotify's Web API is [for Premium accounts](https://developer.spotify.com/documentation/web-api/concepts/apps).
4. Keys go in `~/.config/concert-master/secrets.env`:

   ```
   SPOTIFY_CLIENT_ID=yours
   SPOTIFY_CLIENT_SECRET=yours
   # only for backend = "anthropic_api"
   # ANTHROPIC_API_KEY=yours
   ```

5. Run `.venv/bin/cm spotify auth` once to authorise in the browser, then `.venv/bin/cm doctor` to see what is still missing. The GitHub lines are for optional features and can stay red.

Then (use a `git clone` copy for these; each finished step is committed locally and not pushed):

- Rewrite the research notes for one concert: `.venv/bin/cm run --concert 2027-02-12-eroica --stages research --force --no-push`
- Build one playlist in your own account: delete `playlist.json` in that concert's folder first (it points to my playlist), then run `.venv/bin/cm run --concert 2027-02-12-eroica --stages spotify --force --no-push`

Everything else is optional: talking about concerts in ChatGPT and saving the conversation to your own private repository ([chatgpt/SETUP.md](chatgpt/SETUP.md)), scheduled jobs on a Mac (`ops/install-macos.sh`), and sample GitHub Actions ([examples/github-workflows](examples/github-workflows), kept there so they do not run by themselves).

## Where things are

```
orchestra.toml which orchestra: the one file to change for another
concerts/      one folder per concert; start at concerts/INDEX.md
content/en/    English edition used by the site
src/           the program and the web page
tests/         tests
```

To run the tests: `.venv/bin/pip install -e '.[dev]'`, then `.venv/bin/python -m pytest` and `node --test tests/*.test.mjs`.

## Music writing on the WeChat account 鱼头烤玉米

All in Chinese.

- [Meeting Beethoven's Fourth Piano Concerto again, in another pair of hands](https://mp.weixin.qq.com/s/8aqqQRsiLgZjsG-r1PVM1Q) (the concert of 15 October 2026)
- [The first three APO symphonic concerts of 2026](https://mp.weixin.qq.com/s/BedX7sYNgmvDT7WpbQQKEQ)
- [My own history with recordings of Bach's Cello Suites](https://mp.weixin.qq.com/s/5DsDKrgjZhyRVI2ZZ0shZA)
- [Erlkönig: the line between fear and explanation](https://mp.weixin.qq.com/s/UoQzgWwpF0c-0H9g_MsWRg)

## Licence

The program is [MIT](LICENSE). The written content is [CC BY-NC 4.0](CONTENT-LICENSE.md): you may republish and adapt it with credit, but not sell it.

This is a personal project with no connection to Auckland Philharmonia or Spotify. Times, venues and tickets are on the [orchestra's website](https://aucklandphil.nz).
