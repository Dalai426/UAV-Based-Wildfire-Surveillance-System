"use client"

import { useState } from "react"

import { Button } from "@/components/ui/button"

type FootagePlayerProps = {
  footageUrl: string | null
}

const frame =
  "flex aspect-video flex-col items-center justify-center gap-3 rounded-xl bg-slate-900 px-6 text-center text-white"

export function FootagePlayer({ footageUrl }: FootagePlayerProps) {
  const [failed, setFailed] = useState(false)

  if (!footageUrl) {
    return (
      <div className={frame}>
        No footage is available for this incident yet.
      </div>
    )
  }

  // The link from the backend works for 15 minutes, so an old page can fail
  if (failed) {
    return (
      <div className={frame}>
        <p>The video could not be loaded. Its link may have expired.</p>

        <Button
          onClick={() => window.location.reload()}
          className="bg-orange-500 hover:bg-orange-600"
        >
          Reload
        </Button>
      </div>
    )
  }

  return (
    <video
      key={footageUrl}
      src={footageUrl}
      controls
      playsInline
      preload="metadata"
      onError={() => setFailed(true)}
      className="aspect-video w-full rounded-xl bg-black"
    />
  )
}
