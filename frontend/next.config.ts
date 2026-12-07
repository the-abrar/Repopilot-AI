/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  output: "standalone",
  transpilePackages: ["mermaid"],
  async rewrites() {
    return [];
  },
};

export default nextConfig;
