import type { Metadata } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import { Analytics } from "@vercel/analytics/next";
import { MotionProvider } from "@/components/motion";
import { ServerWaking } from "@/components/server-waking";
import "./globals.css";

// Geist for everything — headings get tighter tracking and heavier weights
// rather than a second family. Geist Mono, its sibling, is used for ledger
// columns, where digits have to line up. Both are variable fonts, so every
// weight comes from one file.
const geist = Geist({
  variable: "--font-geist",
  subsets: ["latin"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
});

export const metadata: Metadata = {
  title: "InterviewIQ",
  description: "Resume-driven skills interviews, graded twice and reviewed by a human.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="en"
      data-scroll-behavior="smooth"
      className={`${geist.variable} ${geistMono.variable} h-full antialiased`}
    >
      <body className="flex min-h-full flex-col">
        <MotionProvider>
          {children}
          <ServerWaking />
        </MotionProvider>
        <Analytics />
      </body>
    </html>
  );
}
