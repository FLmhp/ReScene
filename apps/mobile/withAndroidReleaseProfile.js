const { withGradleProperties } = require("expo/config-plugins");

/** R8 keeps shrinking code; this flag drops unused release resources too. */
const KEY = "android.enableShrinkResourcesInReleaseBuilds";

module.exports = function withAndroidReleaseProfile(config) {
  return withGradleProperties(config, (mod) => {
    const existing = mod.modResults.find(
      (item) => item.type === "property" && item.key === KEY,
    );
    if (existing) existing.value = "true";
    else mod.modResults.push({ type: "property", key: KEY, value: "true" });
    return mod;
  });
};
