import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

const config = [
  ...nextVitals,
  ...nextTs,
  {
    rules: {
      // API data must never be injected as HTML. The single exception (the nonce'd theme boot
      // script in app/layout.tsx) carries an explicit disable comment.
      "react/no-danger": "error",
      "no-restricted-globals": ["error", { name: "localStorage", message: "Use window.localStorage for UI preferences only; never store tokens or financial data." }],
      "@typescript-eslint/no-unused-vars": ["error", { argsIgnorePattern: "^_", varsIgnorePattern: "^_" }],
      "@next/next/no-img-element": "off", // data: URLs (locally rendered QR codes) are not optimisable
    },
  },
  { ignores: [".next/**", "node_modules/**", "next-env.d.ts", "public/sw.js"] },
];

export default config;
