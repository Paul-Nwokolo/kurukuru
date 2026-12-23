import { createContext, useContext } from 'react'

/**
 * Whether the signed-in account may change anything.
 *
 * This decides what is worth showing, not what is allowed: the backend refuses
 * a viewer's writes whatever the page offers. `SessionGate` provides it.
 */
export const CanWriteContext = createContext(false)

export function useCanWrite(): boolean {
  return useContext(CanWriteContext)
}
