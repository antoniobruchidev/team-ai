// app.json is the base; this adds what depends on the build: the Google Cast receiver.
// CAST_APP_ID (env) wins over cast.json. Empty: the app has no Cast button.
const castFile = require('./cast.json');

module.exports = ({ config }) => {
  const receiverAppId = process.env.CAST_APP_ID ?? castFile.receiverAppId;
  return {
    ...config,
    extra: { ...config.extra, castReceiverAppId: receiverAppId },
    plugins: [
      ...(config.plugins ?? []),
      ['react-native-google-cast', receiverAppId ? { receiverAppId } : {}],
    ],
  };
};
