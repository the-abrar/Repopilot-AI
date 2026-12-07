"use client";

import { useEffect, useRef } from "react";
import { motion } from "framer-motion";
import { cn } from "@/lib/utils";

type AvatarState = "idle" | "thinking" | "speaking";

interface AIAvatarProps {
  state?: AvatarState;
  size?: number | "sm" | "md" | "lg";
  className?: string;
}

const SIZE_CLASSES: Record<string, string> = {
  sm: "min-w-[32px] max-w-[32px] min-h-[32px] max-h-[32px]",
  md: "min-w-[40px] max-w-[40px] min-h-[40px] max-h-[40px]",
  lg: "min-w-[56px] max-w-[56px] min-h-[56px] max-h-[56px]",
};

const SIZE_TAILWIND: Record<string, string> = {
  sm: "w-8 h-8",
  md: "w-10 h-10",
  lg: "w-14 h-14",
};

const PLAYBACK_RATE: Record<AvatarState, number> = {
  idle: 0.85,
  thinking: 1.9,
  speaking: 1.4,
};

export function AIAvatar({
  state = "idle",
  size = "md",
  className,
}: AIAvatarProps) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const dim = typeof size === "number" ? size : undefined;
  const fixed = SIZE_CLASSES[size as keyof typeof SIZE_CLASSES];
  const tw = SIZE_TAILWIND[size as keyof typeof SIZE_TAILWIND] ?? SIZE_TAILWIND.md;

  useEffect(() => {
    const video = videoRef.current;
    if (!video) return;
    video.playbackRate = PLAYBACK_RATE[state];
  }, [state]);

  const scaleAnim =
    state === "idle"
      ? [1, 1.04, 1]
      : state === "speaking"
      ? [1, 1.1, 0.98, 1.07, 1]
      : [1, 1.02, 1];

  return (
    <motion.div
      className={cn(
        "relative inline-block select-none rounded-full overflow-hidden bg-black border border-white/35 shadow-[0_0_40px_rgba(56,189,248,0.4)] shrink-0",
        dim ? `w-[${dim}px] h-[${dim}px] min-w-[${dim}px] max-w-[${dim}px] min-h-[${dim}px] max-h-[${dim}px]` : `${tw} ${fixed}`,
        className,
      )}
      animate={{ scale: scaleAnim }}
      transition={{
        duration: state === "thinking" ? 3 : state === "speaking" ? 0.9 : 4,
        repeat: Infinity,
        ease: "easeInOut",
      }}
    >
      <div
        className="absolute inset-0 rounded-full pointer-events-none mix-blend-screen"
        style={{
          background:
            "linear-gradient(to bottom right, rgba(255,255,255,0.45) 0%, rgba(255,255,255,0.05) 45%, transparent 100%)",
        }}
      />
      <video
        ref={videoRef}
        autoPlay
        loop
        muted
        playsInline
        preload="metadata"
        className="w-full h-full object-cover scale-[1.22] block"
        poster="/images/puffin-bg.jpg"
      >
        <source src="/videos/ai-orb.mp4" type="video/mp4" />
        <source
          src="https://cdn.dribbble.com/userupload/48144721/file/large-283c9fed812ee7d0d5b57dc168e40ca8.mp4"
          type="video/mp4"
        />
      </video>
      <motion.div
        className="absolute inset-[-18%] rounded-full pointer-events-none"
        animate={{
          scale: state === "thinking" ? [1, 1.25, 1] : [1, 1, 1],
          opacity: [0.4, 0.9, 0.4],
        }}
        transition={{
          duration: state === "thinking" ? 1.5 : 4,
          repeat: Infinity,
          ease: "easeInOut",
        }}
      >
        <div className="inset-[-8%] rounded-full border border-cyan-400/40 bg-gradient-to-tr from-cyan-400/20 via-indigo-500/10 to-transparent blur-xl" />
      </motion.div>
    </motion.div>
  );
}
