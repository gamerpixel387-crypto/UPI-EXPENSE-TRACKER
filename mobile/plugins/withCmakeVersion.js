/**
 * Pins the CMake version used for the app's native code.
 *
 * Android's default CMake (3.22.1) ships ninja 1.10.2, which rejects any path
 * over 260 characters. React Native's generated files exceed that on Windows
 * unless the project sits in a very short folder. Newer CMake packages ship a
 * ninja that honours Windows' LongPathsEnabled setting.
 */
const { withAppBuildGradle } = require('expo/config-plugins');

const MARKER = '// @generated withCmakeVersion';

module.exports = function withCmakeVersion(config, { version }) {
  return withAppBuildGradle(config, (cfg) => {
    const src = cfg.modResults.contents;
    if (src.includes(MARKER)) return cfg;
    if (!/^android \{$/m.test(src)) {
      throw new Error('withCmakeVersion: could not find the android block in app/build.gradle');
    }
    cfg.modResults.contents = src.replace(
      /^android \{$/m,
      `android {\n    ${MARKER}\n    externalNativeBuild { cmake { version "${version}" } }`,
    );
    return cfg;
  });
};
