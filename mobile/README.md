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

`eas.json` sets `"appVersionSource": "remote"`: EAS keeps the build numbers, the version comes from `app.json`. The app carries no Expo project id in `app.json` (the public repository keeps it out). It is read from the `EAS_PROJECT_ID` environment variable: set it where you build, and for EAS cloud builds add it as an EAS environment variable too. Step 1 below shows where the id comes from.

An installable "preview" build for Android (an APK):

```bash
cd mobile
npx eas-cli@latest build -p android --profile preview
```

Or build and install on an Android phone connected to this machine:

```bash
cd mobile
npx expo run:android
```

The iPhone app goes through TestFlight and needs a paid Apple developer account. This builds it and sends it to App Store Connect:

```bash
cd mobile
npx eas-cli@latest build -p ios --profile testflight
npx eas-cli@latest submit -p ios --profile testflight --latest
```

No Apple password is needed: an App Store Connect API key (App Store Connect → Users and Access → Integrations) does the signing and the upload. Before the build, set `EXPO_ASC_API_KEY_PATH`, `EXPO_ASC_KEY_ID`, `EXPO_ASC_ISSUER_ID`, `EXPO_APPLE_TEAM_ID` and `EXPO_APPLE_TEAM_TYPE` in your shell. The first build registers the identifier and creates the certificate and profile; answer No when it offers to set up push notifications (see step 7 below). Then create the app once on the App Store Connect website with that identifier, and submit. For the submit, EAS reads the app's number and the key from `ios` under `submit.testflight` in `eas.json` (`ascAppId`, `ascApiKeyPath`, `ascApiKeyId`, `ascApiKeyIssuerId`): put them there only while you submit and never commit them, as the repository is public.

The identifier, `dev.antoniobruchi.teamai`, is permanent; if you build your own copy, use one of your own.

### Push notifications (the owner sets these up once)

Notifications for a workflow's waiting nodes (see "Answer waiting nodes on the phone" in `docs/guide/mobile-app.md`) need a Firebase project and an Expo project. Until then the app builds and works without them, and the bell on the workflow list is not shown.

1. In `mobile/`, run `npx eas-cli@latest init` to create the EAS project under your Expo account. It prints the project ID. Keep it out of `app.json` and set `EAS_PROJECT_ID=<id>` where you build. For EAS cloud builds, add it as an EAS environment variable too.
2. In the Firebase console, create a project and add an Android app with package `dev.teamai.app`. Download `google-services.json`.
3. For a local build, put the file at `mobile/google-services.json`; git ignores it. For an EAS build, upload it as a file environment variable named `GOOGLE_SERVICES_JSON`: `npx eas-cli@latest env:create --name GOOGLE_SERVICES_JSON --type file --visibility secret --environment preview --value ./google-services.json`.
4. In Firebase, go to Project settings, Service accounts, and generate a new private key. In `mobile/`, run `npx eas-cli@latest credentials -p android`, choose a build profile (the key is kept for the app, so any profile will do), then Google Service Account, then "Manage your Google Service Account Key for Push Notifications (FCM V1)", and upload the key.
5. Build a new preview APK and install it.
6. In the app, open the workflow list, tap a workflow's bell and allow notifications. Then close the app and run a workflow with a Human input while the app is closed.
7. For iPhone: create a key with Apple Push Notifications service in your Apple developer account (Keys), then add it with `npx eas-cli@latest credentials -p ios`, choosing to use your own key file.

People who install your APK need none of this. Their TeamAI only needs outbound internet to reach `exp.host`.

## Cast to a TV

The Cast button in the top bar sends the picked workflow's live canvas to a Chromecast or Google TV on the same Wi-Fi. Pick another workflow on the phone and the TV follows it. The TV only shows the canvas: it takes no input and never changes anything in TeamAI. The workflow's Operator can move the TV's view (focus a node, zoom out, open a box, go back) when you ask it; see "Steer the TV through the Operator" in `docs/guide/mobile-app.md`.

The TV gets the canvas in one of two ways:

- **Relay** (the default): the phone reads the workflow's feed from TeamAI and passes it to the TV. While it relays, the app keeps the phone's screen on; if the app closes or goes to the background anyway, the TV keeps the last frame, dimmed.
- **Direct**: when Settings → TV address holds an HTTPS address the TV can reach TeamAI at (for example `https://teamai.example.com`), the phone gives the TV a short-lived token for that one workflow and the TV reads the feed itself, so it keeps updating while the phone is locked or the app is closed. Stop casting ends it; a TV left casting stops 12 hours after the phone last renewed it (the app renews while it is open). If the TV cannot connect, the phone falls back to the relay.

The Cast button only appears in a build that has a receiver app ID (below). Expo Go has no Cast support: it needs your own build of the app.

## Cast with your own receiver

A Cast receiver is a web page registered under an app ID in the Google Cast developer console. The app carries only the ID; the page's address lives in the console.

1. Build the TV page: `cd frontend && npm run build:tv`. It writes `frontend/dist-tv`, built to be served under `/tv/`.
2. Put `frontend/dist-tv` on any static HTTPS host under `/tv/`, for example `https://tv.example.com/tv/`. It serves files only, never data. For direct mode, either serve the page on the same hostname as the TV address (which passes `/api/tv/` and `/ws/tv` to TeamAI and nothing else), or list the page's origin in TeamAI's `.env` as `HARNESS_TV_ORIGINS=https://tv.example.com` (it replaces the published page's origin, which TeamAI lets in by default; comma-separated exact `https://` origins; anything else is ignored with a warning). List only an origin you control: every page on it can use a TV token it gets, so a shared host such as `*.github.io` is a poor choice.
3. In your own Google Cast developer console account, add a Custom Receiver with that URL. Note the app ID it gives you (eight characters, for example `ABCD1234`).
4. While the receiver is unpublished, register your Chromecast or Google TV as a test device in the console (by its serial number), then restart the TV.
5. Give the build the ID: put it in `mobile/cast.json` (`{"receiverAppId": "ABCD1234"}`), or set `CAST_APP_ID=ABCD1234` when you build; the environment variable wins. Then build the app as below. With no ID the app has no Cast button.

Once you publish the receiver in the console it loads on any Cast device, with no test-device step.

## Signing in

Sign in with the link TeamAI shows under `Connect phone` in Settings → Devices (scan its QR code or paste the link). The link must start with `https`: the app refuses plain `http`. See `docs/guide/phone-access.md` for reaching TeamAI over Tailscale. Examples in this repository use `100.64.0.1` and port `7440`.

## Licence

The app is source-available under the [PolyForm Noncommercial License 1.0.0](LICENSE.md): you can read it, build it and change it for noncommercial use, but not sell it. The rest of the repository is under the AGPL (see the root `README.md`). For a commercial licence, get in touch through https://antoniobruchi.dev.
