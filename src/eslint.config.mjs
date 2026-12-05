import tseslint from "typescript-eslint";

export default tseslint.config(
  {
    ignores: [
      "**/node_modules/**",
      "**/.venv/**",
      "**/venv/**",
      "**/.git/**",
      "**/dist/**",
      "**/build/**",
      "**/coverage/**",
      "**/.cache/**",
    ],
  },
  {
    files: ["frontend/**/*.{ts,tsx}"],
    extends: [tseslint.configs.recommended],
    rules: {
      // Underscored parameters retain required callback and interface signatures.
      "@typescript-eslint/no-unused-vars": ["error", { argsIgnorePattern: "^_" }],
    },
  },
);
