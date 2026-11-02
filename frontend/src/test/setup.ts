import '@testing-library/jest-dom/vitest'
import { openFileGate } from '../api/fileQueue'

openFileGate() // the app opens it once the canvas data has loaded; component tests start with it open
