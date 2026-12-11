// app.json is the base; this adds what depends on the build: the Google Cast receiver.
// CAST_APP_ID (env) wins over cast.json. Empty: the app has no Cast button.
// The Cast SDK is pinned: the plugin's default ('+', the newest) pulls 23.x, built with
// Kotlin 2.4 and needing compileSdk 37, which this React Native does not build with.
const CAST_FRAMEWORK_VERSION = '22.1.0';
const castFile = require('./cast.json');

module.exports = ({ config }) => {
  const receiverAppId = process.env.CAST_APP_ID ?? castFile.receiverAppId;
  return {
    ...config,
    extra: { ...config.extra, castReceiverAppId: receiverAppId },
    plugins: [
      ...(config.plugins ?? []),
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
