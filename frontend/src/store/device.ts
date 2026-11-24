import { create } from 'zustand'

export type DeviceRefusal = 'device_pending' | 'device_denied'

/** The one signal that this device is not (or no longer) allowed. The API client and the sockets set
 * it; App reads it and shows the waiting page, so no component handles a refusal itself. */
export const useDevice = create<{ refusal: DeviceRefusal | null }>()(() => ({ refusal: null }))

export const setDeviceRefusal = (refusal: DeviceRefusal) => useDevice.setState({ refusal })
