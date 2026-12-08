"use client"

import { useState } from "react"

import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog"

import { closeDetection, ApiError } from "@/lib/api"
import { getApiToken } from "@/lib/auth-token"

type DetectionInfoProps = {
  id: string
  timestamp: string
  confidence: number
  latitude: number
  longitude: number
  initialStatus: "Open" | "Verified" | "Closed"
  onStatusChange: (status: "Open" | "Verified" | "Closed") => void
}

export function DetectionInfo({
  id,
  timestamp,
  confidence,
  latitude,
  longitude,
  initialStatus,
  onStatusChange,
}: DetectionInfoProps) {
  const [status, setStatus] = useState(initialStatus)
  const [isClosing, setIsClosing] = useState(false)
  const [closeError, setCloseError] = useState("")

  const mapOffset = 0.015
  const boundingBox = [
    longitude - mapOffset,
    latitude - mapOffset,
    longitude + mapOffset,
    latitude + mapOffset,
  ].join(",")

const mapUrl =
  `https://www.openstreetmap.org/export/embed.html` +
  `?bbox=${boundingBox}` +
  `&layer=mapnik` +
  `&marker=${latitude},${longitude}`

async function handleCloseIncident() {
  if (isClosing) return

  setIsClosing(true)
  setCloseError("")

  try {
    const token = await getApiToken()

    await closeDetection(id, token)

    setStatus("Closed")
    onStatusChange("Closed")

  } catch (error) {
    console.error("Failed to close incident:", error)

    if (error instanceof ApiError) {
      switch (error.status) {
        case 400:
          setCloseError("Invalid close incident request.")
          break

        case 401:
          setCloseError("Your session may have expired. Please sign in again.")
          break

        case 403:
          setCloseError("You are not authorized to close this incident.")
          break

        case 404:
          setCloseError("The incident could not be found.")
          break

        case 409:
          setCloseError("The incident cannot be closed in its current state. Refresh the page.")
          break

        default:
          setCloseError("Unable to close the incident. Please try again.")
      }
    } else {
      setCloseError("Unable to close the incident. Please try again.")
    }

  } finally {
    setIsClosing(false)
  }
}

  return (
    <div className="mt-6 grid gap-6 md:grid-cols-2">

      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            Detection data
          </CardTitle>
        </CardHeader>

        <CardContent className="space-y-4">
          <div>
            <p className="text-sm text-slate-500">
              Timestamp
            </p>

            <p className="font-medium text-slate-900">
              {new Date(timestamp).toLocaleString("en-GB", {
                day: "2-digit",
                month: "2-digit",
                year: "numeric",
                hour: "2-digit",
                minute: "2-digit",
                second: "2-digit",
              })}
            </p>
          </div>

          <div>
            <p className="text-sm text-slate-500">
              Confidence
            </p>

            <p className="font-medium text-slate-900">
              {confidence.toFixed(2)}%
            </p>
          </div>

          <div>
            <p className="text-sm text-slate-500">
              Status
            </p>

            <p className="font-medium text-slate-900">
              {status}
            </p>
          </div>

          <div>
            <p className="text-sm text-slate-500">
              Record ID
            </p>

            <p className="font-medium text-slate-900">
              {id}
            </p>
          </div>
        </CardContent>
      </Card>

      <div className="flex flex-col">

        <Card>
          <CardHeader>
            <CardTitle className="text-base">
              Coordinates
            </CardTitle>
          </CardHeader>

          <CardContent className="space-y-4">
            <div>
              <p className="text-sm text-slate-500">
                Latitude
              </p>

              <p className="font-medium text-slate-900">
                {latitude.toFixed(4)}
              </p>
            </div>

            <div>
              <p className="text-sm text-slate-500">
                Longitude
              </p>

              <p className="font-medium text-slate-900">
                {longitude.toFixed(4)}
              </p>
            </div>
          </CardContent>
        </Card>
        
        {(status === "Open" || status === "Verified") && (
          //TODO: For now, button will apear for both. Change for only verified later.
          <div className="mt-8 flex flex-col items-center">
            <AlertDialog>
              <AlertDialogTrigger
                disabled={isClosing}
                render={
                  <Button
                    className="h-12 min-w-52 rounded-xl bg-[#FF6B0B] px-12 text-base text-white hover:bg-[#E85F00]"
                  />
                }
              >
                {isClosing ? "Closing..." : "Close incident"}
              </AlertDialogTrigger>

              <AlertDialogContent>
                <AlertDialogHeader>
                  <AlertDialogTitle>
                    Close this incident?
                  </AlertDialogTitle>

                  <AlertDialogDescription>
                    This will mark the verified wildfire incident as closed.
                  </AlertDialogDescription>
                </AlertDialogHeader>

                <AlertDialogFooter>
                  <AlertDialogCancel>
                    Cancel
                  </AlertDialogCancel>

                  <AlertDialogAction
                    onClick={handleCloseIncident}
                    disabled={isClosing}
                    className="bg-[#FF6B0B] text-white hover:bg-[#E85F00]"
                  >
                    {isClosing ? "Closing..." : "Close incident"}
                  </AlertDialogAction>
                </AlertDialogFooter>
              </AlertDialogContent>
            </AlertDialog>

            {closeError && (
              <p className="mt-3 text-sm text-red-600">
                {closeError}
              </p>
            )}
          </div>
        )}

        {status === "Closed" && (
          <div className="mt-8 rounded-xl border border-green-200 bg-green-50 px-6 py-3 text-center text-sm font-medium text-green-700">
            Incident closed
          </div>
        )}

      </div>

      <Card className="md:col-span-2">
        <CardHeader>
          <CardTitle className="text-base">
            Detection location
          </CardTitle>
        </CardHeader>

        <CardContent>
          <iframe
            title="Wildfire detection location"
            src={mapUrl}
            className="h-[400px] w-full rounded-xl border border-slate-200"
            loading="lazy"
          />
        </CardContent>
      </Card>

    </div>
  )
}