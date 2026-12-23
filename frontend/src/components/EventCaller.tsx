import type { InstanceEvent } from '../api/client'

/**
 * Who asked for this event. Renders nothing when nobody did — a reconciler
 * correction, or an event recorded before callers were.
 */
export function EventCaller({ event }: { event: InstanceEvent }) {
  if (!event.username) return null
  return (
    <span className="ml-2 text-xs text-text-subtle">
      by {event.username}
      {event.token_name && ` (token: ${event.token_name})`}
    </span>
  )
}
