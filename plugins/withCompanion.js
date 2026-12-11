const fs = require('node:fs/promises');
const path = require('node:path');
const { withAndroidManifest, withMainApplication, withDangerousMod } = require('expo/config-plugins');

function manifest(doc) {
  const root = doc.manifest;
  const permissions = root['uses-permission'] ||= [];
  if (!permissions.some(p => p.$['android:name'] === 'android.permission.CAMERA')) {
    permissions.push({ $: { 'android:name': 'android.permission.CAMERA' } });
  }
  const features = root['uses-feature'] ||= [];
  for (const feature of ['android.hardware.camera', 'android.hardware.camera.front', 'android.hardware.camera.autofocus']) {
    if (!features.some(p => p.$['android:name'] === feature)) {
      features.push({ $: { 'android:name': feature, 'android:required': 'false' } });
    }
  }
  const queries = root.queries ||= [{}];
  const intents = queries[0].intent ||= [];
  if (!intents.some(i => i.action?.some(a => a.$['android:name'] === 'android.intent.action.TTS_SERVICE'))) {
    intents.push({ action: [{ $: { 'android:name': 'android.intent.action.TTS_SERVICE' } }] });
  }
  return doc;
}

function register(source) {
  const line = 'add(app.inkpulse.companion.InkCompanionPackage())';
  if (source.includes(line)) return source;
  const needle = 'PackageList(this).packages.apply {';
  if (!source.includes(needle)) throw new Error('无法在 Android 应用入口注册陪伴模块。');
  return source.replace(needle, needle + '\n          ' + line);
}

async function copyModule(android) {
  const target = path.join(android, 'app/src/main/java/app/inkpulse/companion');
  await fs.mkdir(target, {recursive:true});
  for (const name of ['InkCompanionPackage.kt', 'InkCompanion.java', 'FrontStream.java', 'SpeechOutput.java', 'QuestionImagePicker.java']) {
    await fs.copyFile(path.join(__dirname, 'companion', name), path.join(target, name));
  }
}

module.exports = function withCompanion(config) {
  config = withAndroidManifest(config, mod => { manifest(mod.modResults); return mod; });
  config = withMainApplication(config, mod => { mod.modResults.contents = register(mod.modResults.contents); return mod; });
  return withDangerousMod(config, ['android', async mod => { await copyModule(mod.modRequest.platformProjectRoot); return mod; }]);
};
module.exports.manifest = manifest;
module.exports.register = register;
module.exports.copyModule = copyModule;
