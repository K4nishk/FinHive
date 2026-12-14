import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["dist/**", "node_modules/**", "playwright-report/**", "test-results/**", "src/api/schema.d.ts"] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ["scripts/**/*.mjs", "e2e/**/*.ts"],
    languageOptions: { globals: { process: "readonly", console: "readonly", URL: "readonly" } },
  },
  {
    files: ["src/**/*.{ts,tsx}"],
    plugins: { "react-hooks": reactHooks },
    rules: {
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "warn",
    },
  },
  // OWASP Top 10:2025 A05 (wave 4b, lane W-SEC). React escapes every text it renders, so no source file may
  // write HTML by hand. This is `react/no-danger` (dangerouslySetInnerHTML) widened to the other sinks, and
  // written with core ESLint so no plugin is added. `tests/security/test_web_sinks.py` scans the same names
  // as plain text, and `hostileText.test.tsx` proves hostile text renders as text. Tests are left out: they
  // may read `innerHTML` to assert what was drawn.
  {
    files: ["src/**/*.{js,jsx,ts,tsx}"],
    ignores: ["src/**/*.test.{js,jsx,ts,tsx}"],
    rules: {
      "no-restricted-syntax": [
        "error",
        {
          selector: "JSXAttribute[name.name='dangerouslySetInnerHTML']",
          message: "dangerouslySetInnerHTML writes HTML by hand (OWASP A05). Render text, not markup.",
        },
        {
          selector: "Property[key.name=/^(dangerouslySetInnerHTML|innerHTML|outerHTML)$/]",
          message: "Do not hand over HTML to be written (OWASP A05).",
        },
        {
          selector: "MemberExpression[property.name=/^(innerHTML|outerHTML|insertAdjacentHTML)$/]",
          message: "innerHTML, outerHTML and insertAdjacentHTML write HTML by hand (OWASP A05).",
        },
        {
          selector: "CallExpression[callee.object.name='document'][callee.property.name=/^write(ln)?$/]",
          message: "document.write writes HTML by hand (OWASP A05).",
        },
        {
          // Any `eval` name: a call, `window.eval`, `(0, eval)(x)` and `const e = globalThis.eval`.
          selector: "Identifier[name='eval']",
          message: "eval runs text as code (OWASP A05).",
        },
        {
          selector: "MemberExpression[computed=true][property.value='eval']",
          message: "eval runs text as code (OWASP A05).",
        },
        {
          selector: "CallExpression[callee.name='Function']",
          message: "Function(...) runs text as code, with or without new (OWASP A05).",
        },
        {
          selector:
            "MemberExpression[computed=true][property.value=/^(innerHTML|outerHTML|insertAdjacentHTML)$/]",
          message: "innerHTML, outerHTML and insertAdjacentHTML write HTML by hand (OWASP A05).",
        },
        {
          selector: "Property[key.value=/^(dangerouslySetInnerHTML|innerHTML|outerHTML)$/]",
          message: "Do not hand over HTML to be written (OWASP A05).",
        },
        {
          selector: "NewExpression[callee.name='Function']",
          message: "new Function runs text as code (OWASP A05).",
        },
      ],
    },
  },
);
