const fs = require('node:fs/promises');
const path = require('node:path');
const { AndroidConfig, withAndroidManifest, withDangerousMod } = require('expo/config-plugins');

module.exports = function withUsbNetwork(config) {
  config = withAndroidManifest(config, mod => {
    const app = AndroidConfig.Manifest.getMainApplicationOrThrow(mod.modResults);
    app.$['android:networkSecurityConfig'] = '@xml/inkpulse_usb_network';
    return mod;
  });
  return withDangerousMod(config, ['android', async mod => {
    const xml = path.join(mod.modRequest.platformProjectRoot, 'app/src/main/res/xml');
    await fs.mkdir(xml, { recursive: true });
    await fs.copyFile(path.join(__dirname, 'inkpulse_usb_network.xml'), path.join(xml, 'inkpulse_usb_network.xml'));
    return mod;
  }]);
};
