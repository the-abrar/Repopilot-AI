declare module "refractor" {
  const refractor: {
    register: (language: unknown) => void;
  };
  export default refractor;
}

declare module "refractor/lang/*" {
  const language: unknown;
  export default language;
}
