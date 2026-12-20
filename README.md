# T3 Setup: never hit your Claude limit again

If you use **T3 Code** and have **two or more Claude accounts**, this tool switches between them for you.

Claude allows only so much use every 5 hours. When the account you're using is almost used up, this tool moves your work to another account that still has room. When the first account's limit resets, it moves back. You keep working without doing anything.

```
 Claude 1 almost used up ──► your chats move to Claude 2 ──► Claude 1 resets ──► ready again
```

---

## The easiest way: let Claude set it up for you

1. Open **T3 Code** (or the Claude app).
2. Start a new chat and paste this message:

   > Set this up for me: https://github.com/adi0900/T3-Setup

3. Do what it asks. You'll need to **sign in to each Claude account** in your browser, because only you can do that.

That's it.

---

## Windows

The same rotation works on Windows. Open **PowerShell** and run:

```powershell
irm https://raw.githubusercontent.com/adi0900/T3-Setup/main/install.ps1 | iex
```

Differences from the macOS setup:

- Credentials are read from Claude Code's own `.credentials.json` in each account's config directory (no Keychain).
- The background job runs at logon (Startup entry); it idles while T3 Code is closed.
- Notifications are balloon tips instead of macOS notifications.
- Shared rules/skills are copied or junctioned instead of symlinked (no Developer Mode needed).
- Job detection needs `pip install psutil`; without it, threads are moved based on T3's status alone.
- Commands are the same: `cswitch status`, `cswitch login acct2`, `cswitch connect`, `cswitch uninstall`.

---

## Or set it up yourself (about 5 minutes)

### Before you start, you need
- **A Mac.** (Windows: see the [Windows](#windows) section above.)
- **T3 Code**, installed and opened at least once. Download it from **https://t3.codes**.
- **Two or more Claude accounts** (for example Pro on two different emails), with the email and password for each.

### Step 1: Open Terminal
Press **⌘ Command + Space**, type **Terminal**, and press **Return**. A window with text opens.

### Step 2: Paste this line and press Return
```sh
curl -fsSL https://raw.githubusercontent.com/adi0900/T3-Setup/main/install.sh | bash
```
Copy it exactly. To paste into Terminal, press **⌘ Command + V**.

### Step 3: Answer its questions
The installer walks you through everything:

| When it says… | Do this |
|---|---|
| *Sign in with your FIRST Claude account* | A browser opens. Sign in to your first Claude account and click **Authorize**. |
| *Add your SECOND Claude account now?* | Press **Return**. A **private** browser window opens. Sign in with your **other** Claude account and click **Authorize**. If it shows a code, copy it, paste it into Terminal and press Return. |
| *Add another Claude account?* | Type **y** if you have a third account, or just press **Return**. |
| *A T3 page will open: click Approve* | Click **Approve** and choose **Full access**. This lets the tool move chats that are already open. |

When you see **Done 🎉**, you're finished. Close Terminal.

---

## What happens now
- Each Claude account appears in T3 as **Claude 1**, **Claude 2** and so on.
- **While T3 is open**, the tool checks every 2 minutes. It uses almost no battery or memory, and nothing runs while T3 is closed.
- When the account in use reaches **90% of its 5-hour limit** (or 95% of its weekly limit), new and open chats move to the account with the most room.
- When an account's limit resets, it's used again automatically.
- A chat that is still running something in the background (a render, a build) waits on its account so the job isn't killed. Once that account passes **92%**, the chat is moved anyway, because a stuck chat is worse than a restarted job. Idle helper servers (such as a Blender MCP server) never hold a chat back.
- It runs quietly with no pop-ups. You only get a notification if **every** account is full, or once a month when the T3 approval needs a click (Terminal: `cswitch connect`).

> **Note:** if a chat is in the middle of answering at the exact moment an account runs out, that one answer stops. The chat is moved to the other account within 2 minutes, and you send your message again.

---

## Commands (optional)
Type these in Terminal. If Terminal says `command not found`, open a new Terminal window first.

| Command | What it does |
|---|---|
| `cswitch status` | Shows how much of each account is used |
| `cswitch login acct3` | Adds another Claude account |
| `cswitch connect` | Renews the T3 approval (needed about once a month) |
| `cswitch uninstall` | Removes the tool. Your accounts and chats stay. |

To run the setup again (safe at any time), paste the line from Step 2 again.

---

## Problems?
| Problem | Fix |
|---|---|
| *"T3 Code isn't set up yet"* | Install T3 from https://t3.codes, open it once, then run Step 2 again. |
| *"Python 3 is missing"* | Paste `xcode-select --install` in Terminal, click **Install**, wait, then run Step 2 again. |
| The browser signs in to the **wrong** account | Use a private window. In Safari: **File → New Private Window**. Paste the sign-in link from Terminal there. |
| *"That was … which is already …"* | You signed in with an account that's already added. Run it again and use your **other** account. |
| Something else | See `~/Library/Application Support/ClaudeSwitch/switch.log`, or open an issue on this page. |

---

## Is it safe?
- Your passwords and logins stay in the Mac's **Keychain**. This tool never copies, stores or sends them anywhere.
- It only talks to Anthropic, to read each account's usage, and to T3 on your own Mac.
- All the code is in this repo: `cswitch.py` and `install.sh`.

---

## For AI assistants setting this up for a user
Run the installer in the user's terminal:
```sh
curl -fsSL https://raw.githubusercontent.com/adi0900/T3-Setup/main/install.sh | bash
```
Without a keyboard attached it skips the sign-in prompts and prints what's left. Then hand the user these steps to run in **their own Terminal**, one at a time, because each opens a browser sign-in that only they can complete:
1. `claude auth login`, only if the installer said Claude Code isn't logged in, then `cswitch init`
2. `cswitch login acct2` (and `acct3`, … for more accounts)
3. `cswitch connect`, where the user clicks **Approve** with **Full access** in T3

Check with `cswitch status`: every account should show a percentage, and the ▶ marks the account new chats use. Never ask the user for passwords or tokens.

MIT License.
