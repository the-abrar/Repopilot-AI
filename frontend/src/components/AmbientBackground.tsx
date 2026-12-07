"use client";

import { useEffect, useState } from "react";

export default function AmbientBackground() {
  const [mounted, setMounted] = useState(false);

  useEffect(() => {
    const id = requestIdleCallback(() => setMounted(true), { timeout: 250 });
    return () => cancelIdleCallback(id);
  }, []);

  if (!mounted) {
    return (
      <div
        className="fixed inset-0 -z-10 overflow-hidden bg-black"
        aria-hidden="true"
      >
        <img
          src="/images/puffin-bg.jpg"
          className="w-full h-full object-cover object-center scale-[1.03]"
          alt=""
          aria-hidden="true"
        />
      </div>
    );
  }

  return (
    <div
      className="fixed inset-0 -z-10 overflow-hidden bg-black"
      aria-hidden="true"
    >
      <video
        autoPlay
        loop
        muted
        playsInline
        preload="metadata"
        poster="/images/puffin-bg.jpg"
        className="w-full h-full object-cover object-center scale-[1.03]"
      >
        <source src="/videos/liquid-ring.mp4" type="video/mp4" />
        <source
          src="https://cdn.dribbble.com/userupload/44755008/file/large-72343b6550d4fa426aafa9f761533c33.mp4"
          type="video/mp4"
        />
      </video>
      <div
        className="absolute inset-0 pointer-events-none"
        style={{
          background:
            "radial-gradient(circle, transparent, rgba(0,0,0,0.25) 50%, rgba(0,0,0,0.6) 100%)",
        }}
      />
    </div>
  );
}
