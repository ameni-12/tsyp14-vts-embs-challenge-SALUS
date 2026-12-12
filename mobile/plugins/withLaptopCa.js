// Expo config plugin: makes the Android build trust the laptop's certificate authority, and
// nothing else, for TLS.
//
// The laptop issues its own server certificate (src/cabinguard/hmi/tls.py). Android apps only
// trust public authorities by default, so the public certificate of the laptop's authority is
// copied into the build as a raw resource and named as the app's only trust anchor in a
// network security config. Certificate checking stays on: a server whose certificate does not
// chain to that authority, or does not name the address, is refused by Android.
//
// This runs only when native code is generated (npx expo prebuild / a build). Expo Go ignores
// it, which is why the link to the laptop cannot work in Expo Go.
//
// app.json:  ["./plugins/withLaptopCa", { "caCertificate": "./certs/laptop-ca.pem" }]
//   caCertificate       copy of <state dir>/hmi-ca-cert.pem from the laptop (public, no key)
//   devServerCleartext  true only for a development build that loads its JavaScript from Metro
//                       over http; leave it out for the app that goes in the car

const fs = require('fs');
const path = require('path');
const { AndroidConfig, withAndroidManifest, withDangerousMod } = require('expo/config-plugins');

const RAW_NAME = 'salus_laptop_ca';
const CONFIG_NAME = 'network_security_config';

function networkSecurityConfigXml({ devServerCleartext = false } = {}) {
  return `<?xml version="1.0" encoding="utf-8"?>
<network-security-config>
    <base-config cleartextTrafficPermitted="${devServerCleartext ? 'true' : 'false'}">
        <trust-anchors>
            <certificates src="@raw/${RAW_NAME}" />
        </trust-anchors>
    </base-config>
</network-security-config>
`;
}

function setNetworkSecurityConfig(manifest) {
  const application = AndroidConfig.Manifest.getMainApplicationOrThrow(manifest);
  application.$['android:networkSecurityConfig'] = `@xml/${CONFIG_NAME}`;
  return manifest;
}

function readAuthority(projectRoot, caCertificate) {
  const source = path.resolve(projectRoot, caCertificate || './certs/laptop-ca.pem');
  if (!fs.existsSync(source)) {
    throw new Error(
      `withLaptopCa: ${source} is missing. Copy the laptop authority's public certificate ` +
        'there first: it is hmi-ca-cert.pem in the laptop state directory ' +
        '(by default ~/.local/state/cabinguard/). Do not copy hmi-ca-key.pem.',
    );
  }
  const pem = fs.readFileSync(source, 'utf8');
  if (/PRIVATE KEY/.test(pem)) {
    throw new Error(`withLaptopCa: ${source} contains a private key. Only the certificate goes in the app.`);
  }
  const certificates = pem.match(/-----BEGIN CERTIFICATE-----/g) || [];
  if (certificates.length !== 1 || !/-----END CERTIFICATE-----\s*$/.test(pem)) {
    throw new Error(`withLaptopCa: ${source} must hold exactly one certificate in PEM form.`);
  }
  return pem;
}

function writeResources(projectRoot, platformRoot, options = {}) {
  const pem = readAuthority(projectRoot, options.caCertificate);
  const res = path.join(platformRoot, 'app', 'src', 'main', 'res');
  fs.mkdirSync(path.join(res, 'raw'), { recursive: true });
  fs.mkdirSync(path.join(res, 'xml'), { recursive: true });
  fs.writeFileSync(path.join(res, 'raw', `${RAW_NAME}.pem`), pem);
  fs.writeFileSync(path.join(res, 'xml', `${CONFIG_NAME}.xml`), networkSecurityConfigXml(options));
}

function withLaptopCa(config, options = {}) {
  config = withAndroidManifest(config, (mod) => {
    mod.modResults = setNetworkSecurityConfig(mod.modResults);
    return mod;
  });
  return withDangerousMod(config, ['android', androidResourcesMod(options)]);
}

function androidResourcesMod(options) {
  return (mod) => {
    writeResources(mod.modRequest.projectRoot, mod.modRequest.platformProjectRoot, options);
    return mod;
  };
}

module.exports = withLaptopCa;
module.exports.networkSecurityConfigXml = networkSecurityConfigXml;
module.exports.setNetworkSecurityConfig = setNetworkSecurityConfig;
module.exports.writeResources = writeResources;
module.exports.androidResourcesMod = androidResourcesMod;
