import type { Metadata } from "next";
import { JetBrains_Mono, Orbitron, Rajdhani } from "next/font/google";
import "./globals.css";

const orbitron = Orbitron({
  variable: "--font-orbitron",
  subsets: ["latin"],
  weight: ["500", "600", "700", "800"],
});

const rajdhani = Rajdhani({
  variable: "--font-rajdhani",
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
});

const jetbrainsMono = JetBrains_Mono({
  variable: "--font-jetbrains-mono",
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
});

export const metadata: Metadata = {
  title: "N.O.V.A. Agent OS v5.0 — HYPERION Command Deck",
  description:
    "AgentWatch-grade Next.js Command Deck for N.O.V.A. Agent OS: bilingual Roman Urdu & English accessibility telemetry, vision OCR, memory vault, and tactical missions.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="en"
      className={`${orbitron.variable} ${rajdhani.variable} ${jetbrainsMono.variable} dark`}
    >
      <body className="font-sans antialiased bg-[#02060f] text-[#e8f4ff] overflow-hidden">
        {children}
      </body>
    </html>
  );
}
