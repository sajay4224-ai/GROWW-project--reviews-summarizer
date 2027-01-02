import type { Metadata, Viewport } from "next";
import { Overpass } from "next/font/google";
import "./globals.css";

const overpass = Overpass({
  subsets: ["latin"],
  weight: ["400", "600", "800"],
  display: "swap",
  variable: "--font-overpass",
});

export const metadata: Metadata = {
  title: "Weekly review pulse",
  description:
    "Weekly summary of English Google Play reviews of the Groww app: top themes, quotes and action ideas.",
  robots: { index: false, follow: false },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en-IN" className={overpass.variable}>
      <body>{children}</body>
    </html>
  );
}
