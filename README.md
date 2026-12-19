# Jester Checker v1.2

Watches your screen for the Jester, Mari and Rin arrival messages in chat, then alerts you and can ping you on Discord with a screenshot.

It only reads your screen. It never clicks or types in the game.

## Download

**[Download Jester Checker for Windows](../../releases/latest)** and double-click the `.exe`. Nothing else needs to be installed.

- The first start takes a few seconds.
- The file isn't code-signed, so Windows may show "Windows protected your PC". Click **More info**, then **Run anyway**, only if you downloaded it from this page and trust it.

## Setup

1. Tick any of **Jester**, **Mari** and **Rin**.
2. Click **Select chat area** and drag a box around the chat.
3. Optional: paste your Discord webhook URL (Mari and Rin can each have their own), and your Discord user ID to be pinged.
4. Click **Save and test webhooks**.
5. Set how often to check, then click **Start watching**.

The chat must be visible on screen.

## Privacy

- Discord messages include a screenshot of your **whole screen**, so post to a channel only you or people you trust can see.
- Settings are saved in `settings.json` next to the app. It holds your webhook URLs, so don't share it.

## Credits

The `.exe` bundles [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) (Apache License 2.0).
