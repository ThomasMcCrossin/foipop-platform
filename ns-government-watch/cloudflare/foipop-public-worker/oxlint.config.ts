// Opt-in type-aware lint pilot for this Worker (oxlint pilot; canary receipt
// oxlint baseline). Pinned to @cloudflare/oxlint-config 0.1.0 (which brings oxlint
// 1.94.0 + tsrs 0.25.0-ts7.1.0-beta through package.json) and requires Node >= 22.18 to
// load this TS config. Run with `npm run lint:oxlint`; it exits nonzero only on new
// error-level findings.
//
// Baseline handling follows the preset's own migration skill (skills/migrate-oxlint-config
// in @cloudflare/oxlint-config): rules that already fire on today's code are demoted to
// "warn" so the pilot gates only regressions against the preset's remaining rules, and each
// warn rule is promoted back to "error" one commit at a time when its findings are fixed.
// Counts below are over src/ + scripts/ after the issue #80 quality_json boundary fix
// (oxlint 1.94.0, 402 warnings). Update this table when promoting or fixing rules.
import cloudflare from "@cloudflare/oxlint-config";
import { defineConfig } from "oxlint";

export default defineConfig({
  ...cloudflare,
  rules: {
    ...cloudflare.rules,
    // Warn baseline (31 rules, post-#80-fix counts):
    "curly": "warn", // 184
    "@typescript-eslint/array-type": "warn", // 50
    "unicorn/prefer-string-replace-all": "warn", // 30
    "typescript/no-unsafe-type-assertion": "warn", // 27
    "typescript/no-non-null-assertion": "warn", // 18
    "quality/no-conditional-empty-object-spread": "warn", // 15
    "quality/no-unsafe-dictionary-type": "warn", // 14
    "typescript/no-unnecessary-type-assertion": "warn", // 13
    "quality/no-known-value-widening": "warn", // 11
    "typescript/no-unsafe-member-access": "warn", // 10
    // Deliberate operational logging in the Worker fetch handler.
    "no-console": "warn", // 10
    "no-unused-vars": "warn", // 9
    "@typescript-eslint/return-await": "warn", // 8
    "unicorn/prefer-string-raw": "warn", // 7
    "unicorn/prefer-at": "warn", // 5
    "unicorn/numeric-separators-style": "warn", // 5
    "quality/no-array-filter-map": "warn", // 4
    "import/consistent-type-specifier-style": "warn", // 3
    "@nkzw/no-instanceof": "warn", // 3
    "unicorn/no-hex-escape": "warn", // 2
    "unicorn/consistent-function-scoping": "warn", // 2
    "@typescript-eslint/require-array-sort-compare": "warn", // 2
    "quality/no-unknown-returns": "warn", // 2
    "unicorn/prefer-top-level-await": "warn", // 1
    "unicorn/prefer-import-meta-properties": "warn", // 1
    "typescript/use-unknown-in-catch-callback-variable": "warn", // 1
    "typescript/no-unsafe-assignment": "warn", // 1
    "typescript/no-unsafe-argument": "warn", // 1
    "@typescript-eslint/await-thenable": "warn", // 1
    "prefer-const": "warn", // 1
    "no-useless-escape": "warn", // 1
  },
});
