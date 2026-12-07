# TeamAI phone app

An Expo (React Native) app for Android and iPhone that talks to your own TeamAI over its existing API. One code base serves both phones. For what it does and how to use it, see `docs/guide/mobile-app.md`.

**Status.** The code is written and its pure logic is covered by unit tests. No agent has run a build, and nobody has run the app on a phone yet, so nothing here says that a screen or a flow works on a device.

## Prerequisites

- Node, installed with nvm (`source ~/.nvm/nvm.sh`), at a version Expo SDK 57 supports. The packages and their versions are in `package.json`.
- `cd mobile && npm install`.

## Tests

From the repository root:

```bash
scripts/test-mobile.sh                      # the whole suite
scripts/test-mobile.sh src/settings.test.ts # one file
```

Run them only through this script: it caps memory at 3 GB and workers at 4, and keeps temporary files off `/tmp`. Never run `jest` bare. The type check is `cd mobile && npm run typecheck`.

## The terminal page

The Operator pane, the Super pane and the shell screen show a terminal in a web view. Its page is a single generated file, `src/terminalHtml.ts`, built from `scripts/build-terminal-html.mjs`, `terminal-web/terminal.ts`, `src/theme.ts`, `src/terminalSize.ts` and the installed `@xterm/xterm` version:

```bash
cd mobile && npm run build:terminal
```

Run it after you change any of those, or upgrade `@xterm/xterm`, and commit the result. `src/terminalHtml.test.ts` fails while the generated file does not match its inputs. Do not edit the generated file by hand.

## Building and installing (the owner runs these)

Nothing below has been run by an agent. The builds upload the project to Expo's servers or need your signing keys, so they are yours to run.

`eas.json` sets `"appVersionSource": "local"`: the version and build numbers come from `app.json`. The app carries no Expo project id. Run `eas init` once, in `mobile/`, before the first EAS build; it adds the id to `app.json`.

Android and iPhone builds, each an installable "preview" build (`eas.json`: internal distribution, an APK on Android):

```bash
cd mobile
eas build -p android --profile preview
eas build -p ios --profile preview
```

Or build and install on an Android phone connected to this machine:

```bash
cd mobile
npx expo run:android
```

The iPhone build needs an Apple developer account and the phone registered with it for internal distribution (EAS asks for the phone's identifier when you run the build).

## Signing in

Sign in with the link TeamAI shows under `Connect phone` in Settings → Devices (scan its QR code or paste the link). The link must start with `https`: the app refuses plain `http`. See `docs/guide/phone-access.md` for reaching TeamAI over Tailscale. Examples in this repository use `100.64.0.1` and port `7440`.

## Licence

The app is source-available under the [PolyForm Noncommercial License 1.0.0](LICENSE.md): you can read it, build it and change it for noncommercial use, but not sell it. The rest of the repository is under the AGPL (see the root `README.md`). For a commercial licence, get in touch through https://antoniobruchi.dev.
