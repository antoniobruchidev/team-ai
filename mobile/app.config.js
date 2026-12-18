// app.json is the base; this adds what depends on the build: the Google Cast receiver.
// CAST_APP_ID (env) wins over cast.json. Empty: the app has no Cast button.
// The Cast SDK is pinned: the plugin's default ('+', the newest) pulls 23.x, built with
// Kotlin 2.4 and needing compileSdk 37, which this React Native does not build with.
const CAST_FRAMEWORK_VERSION = '22.1.0';
const fs = require('fs');
const path = require('path');
const castFile = require('./cast.json');

module.exports = ({ config }) => {
  const receiverAppId = process.env.CAST_APP_ID ?? castFile.receiverAppId;
  // Neither the Expo project id nor google-services.json is in the repo: both come from the build's environment.
  const localGoogle = path.join(__dirname, 'google-services.json');
  const googleServicesFile = process.env.GOOGLE_SERVICES_JSON ?? (fs.existsSync(localGoogle) ? './google-services.json' : undefined);
  const projectId = process.env.EAS_PROJECT_ID;
  return {
    ...config,
    android: { ...config.android, ...(googleServicesFile ? { googleServicesFile } : {}) },
    extra: {
      ...config.extra,
      castReceiverAppId: receiverAppId,
      ...(projectId ? { eas: { ...config.extra?.eas, projectId } } : {}),
    },
    plugins: [
      ...(config.plugins ?? []),
      'expo-notifications',
      [
        'react-native-google-cast',
        {
          ...(receiverAppId ? { receiverAppId } : {}),
          androidPlayServicesCastFrameworkVersion: CAST_FRAMEWORK_VERSION,
        },
      ],
    ],
  };
};
