import type { Metadata, Viewport } from 'next'
import type { ReactNode } from 'react'
import './global.css'

export const metadata: Metadata = {
  title: 'Lab Desk',
  description: 'Drop in a messy file from a lab machine, check what it would change, and approve it.',
}
export const viewport: Viewport = { themeColor: '#ffffff' }

export default function Layout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  )
}
