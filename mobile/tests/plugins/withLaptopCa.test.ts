/** @jest-environment node */
/// <reference types="node" />
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync } from 'fs';
import { tmpdir } from 'os';
import { join } from 'path';

const plugin = require('../../plugins/withLaptopCa');

const CERT = '-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n';

function project(files: Record<string, string>) {
  const root = mkdtempSync(join(tmpdir(), 'salus-plugin-'));
  for (const [name, text] of Object.entries(files)) {
    mkdirSync(join(root, name, '..'), { recursive: true });
    writeFileSync(join(root, name), text);
  }
  return { root, android: join(root, 'android') };
}

describe('network security config for the Android build', () => {
  test('trusts the laptop authority and no other', () => {
    const xml = plugin.networkSecurityConfigXml({});
    expect(xml).toContain('<certificates src="@raw/salus_laptop_ca" />');
    expect(xml.match(/<certificates /g)).toHaveLength(1);
    expect(xml).not.toContain('src="system"');
    expect(xml).not.toContain('src="user"');
  });

  test('forbids unencrypted traffic by default', () => {
    expect(plugin.networkSecurityConfigXml({})).toContain('cleartextTrafficPermitted="false"');
  });

  test('allows unencrypted traffic only when asked, for a development build that loads from Metro', () => {
    const xml = plugin.networkSecurityConfigXml({ devServerCleartext: true });
    expect(xml).toContain('cleartextTrafficPermitted="true"');
  });

  test('never contains an override that would switch certificate checks off', () => {
    expect(plugin.networkSecurityConfigXml({ devServerCleartext: true })).not.toContain('debug-overrides');
  });

  test('points the application at the config', () => {
    const manifest = { manifest: { application: [{ $: { 'android:name': '.MainApplication' } }] } };
    const result = plugin.setNetworkSecurityConfig(manifest);
    expect(result.manifest.application[0].$['android:networkSecurityConfig']).toBe(
      '@xml/network_security_config',
    );
  });
});

describe('copying the laptop authority into the build', () => {
  test('writes the certificate as a raw resource and the config next to it', () => {
    const { root, android } = project({ 'certs/laptop-ca.pem': CERT });
    plugin.writeResources(root, android, { caCertificate: './certs/laptop-ca.pem' });
    const res = join(android, 'app/src/main/res');
    expect(readFileSync(join(res, 'raw/salus_laptop_ca.pem'), 'utf8')).toBe(CERT);
    expect(readFileSync(join(res, 'xml/network_security_config.xml'), 'utf8')).toContain('@raw/salus_laptop_ca');
  });

  test('the build step writes into the Android project folder Expo hands it', () => {
    const { root, android } = project({ 'certs/laptop-ca.pem': CERT });
    // Field names as Expo's prebuild passes them (checked with a real `expo prebuild`).
    plugin.androidResourcesMod({ caCertificate: './certs/laptop-ca.pem' })({
      modRequest: { projectRoot: root, platformProjectRoot: android },
    });
    expect(readFileSync(join(android, 'app/src/main/res/raw/salus_laptop_ca.pem'), 'utf8')).toBe(CERT);
  });

  test('stops the build with instructions when the certificate has not been copied yet', () => {
    const { root, android } = project({});
    expect(() => plugin.writeResources(root, android, { caCertificate: './certs/laptop-ca.pem' })).toThrow(
      /hmi-ca-cert\.pem/,
    );
  });

  test('refuses a file that contains a private key', () => {
    const { root, android } = project({
      'certs/laptop-ca.pem': `${CERT}-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n`,
    });
    expect(() => plugin.writeResources(root, android, { caCertificate: './certs/laptop-ca.pem' })).toThrow(
      /private key/i,
    );
  });

  test('refuses a file that is not one PEM certificate', () => {
    const { root, android } = project({ 'certs/laptop-ca.pem': CERT + CERT });
    expect(() => plugin.writeResources(root, android, { caCertificate: './certs/laptop-ca.pem' })).toThrow(
      /one certificate/,
    );
  });
});
