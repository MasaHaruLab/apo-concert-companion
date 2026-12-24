# Connect ChatGPT: talk about concerts and keep the conversation in your own repository

English · [中文](SETUP.zh-CN.md)

This step is optional. The site works without it.

A ChatGPT project reads your own copy of this repository through ChatGPT's built-in GitHub connection. After you talk, it adds the conversation as a new file under that concert's `discussion/` folder. Local sync and the writing handoff read those files. You need no custom GPT and no token.

Conversations are written into the repository. **Make the copy you use for chatting private.** Do not write them into a public fork.

## Set up once

1. Create a project in ChatGPT, for example "APO concerts".
2. Open [project-instructions.md](project-instructions.md), replace `your-name/concert-master` with your own repository, and paste everything from "I am the APO Concert Companion" onwards into the project's Instructions.
3. Check that the project can use the GitHub connection and can reach your repository.

After that, just talk in the project, for example: "I keep thinking about the slow movement from last night."

## How conversations are filed

- **Where**: `concerts/<year>/<concert folder>/discussion/`. Find the folder through `concerts/INDEX.md` and the concert's `README.md`.
- **How**: always a new file, `YYYY-MM-DD-topic.md`, with `-2`, `-3` if the name is taken. Existing files are never edited, overwritten or deleted.
- **What**: both sides word for word since the last file. Nothing is written twice.
- **If it fails**: ChatGPT says so when the tool is read-only, has no permission or cannot write. It does not pretend the text was saved.

## Sync and check

- `cm sync` pulls new discussion files from GitHub and rebuilds the navigation pages.
- `cm discussion status 2026-10-15` lists the discussions received for one concert.
- `cm verify-channel 2026-10-15` checks that at least one exchange with both sides has reached your computer. It cannot prove that every later turn will be saved; talk for a few turns, then count them in `discussion/`.
- If ChatGPT cannot write to GitHub, export your data from ChatGPT and run `cm discussion import <exported zip> --concert 2026-10-15`.
