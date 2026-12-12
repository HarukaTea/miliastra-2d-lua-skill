import { readFileSync } from 'node:fs';
import { brotliDecompressSync } from 'node:zlib';

let cached;

export function loadDefaultIdentities() {
  if (!cached) {
    const compressed = readFileSync(new URL('./generated/asset-identities.json.br', import.meta.url));
    cached = JSON.parse(brotliDecompressSync(compressed).toString('utf8'));
  }
  return cached;
}
