import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  // Memoizes at build time only the components and hooks that opt in with a
  // "use memo" directive. Compiling everything added about 235 KB gzipped to
  // the client bundle for no measured gain, and it can break code that unit
  // tests and lint pass (tests run uncompiled). Opt a view in once it is
  // measured to be limited by re-renders.
  reactCompiler: { compilationMode: "annotation" },
  allowedDevOrigins: ["127.0.0.1"],
  // Suppress X-Powered-By: Next.js — version disclosure aids fingerprinting.
  poweredByHeader: false,
  // A practice's website keeps its folders' trailing slashes (`/about/` is
  // about/index.html), and this redirect runs before the proxy could tell a
  // website host from the app's. proxy.ts does the same redirect itself on
  // every other host.
  skipTrailingSlashRedirect: true,
  // Strip console.log/debug/warn from production bundles, but keep
  // console.error — those calls carry the failure signal support needs
  // when a user reports a broken page.
  compiler: {
    removeConsole: {
      exclude: ["error"],
    },
  },
  // Standalone output for Docker/Cloud Run deployments
  // This creates a minimal production build with only necessary files
  output: "standalone",
  images: {
    remotePatterns: [
      {
        protocol: "https",
        hostname: "lh3.googleusercontent.com",
        pathname: "/**",
      },
    ],
  },
  async rewrites() {
    // Serve the Firebase auth helper (/__/auth/handler, /__/auth/iframe,
    // /__/firebase/init.json) from this app's own domain, so `authDomain`
    // can be set to our own domain and the Google OAuth consent reads
    // "continue to <our domain>" instead of <project>.firebaseapp.com.
    //
    // These rewrites only route the reserved paths to an internal route
    // handler (app/fbauth-proxy) — they carry NO environment lookup. The
    // proxy *target* (the Firebase-hosted helper) is resolved at REQUEST
    // time inside that handler, because rewrites() is evaluated at build
    // time, when FIREBASE_PROJECT_ID is unset, and because the same image
    // is promoted dev->prod (so a build-time target would be wrong for one
    // of them). Underscore-prefixed dirs are private in Next, so we can't
    // serve /__/* directly; the handler lives under /fbauth-proxy/* instead.
    return [
      {
        // Firebase auth action emails link to /__/auth/action; that one is
        // a real local page. Must precede the catch-all proxy rule below.
        source: "/__/auth/action",
        destination: "/auth/action",
      },
      {
        source: "/__/auth/:path*",
        destination: "/fbauth-proxy/auth/:path*",
      },
      {
        source: "/__/firebase/:path*",
        destination: "/fbauth-proxy/firebase/:path*",
      },
    ];
  },
  async headers() {
    return [
      {
        // Apply COOP to every page EXCEPT the Firebase auth helper paths
        // (/__/auth/*, /__/firebase/*, and their /fbauth-proxy/* targets).
        // signInWithPopup needs the *opener* (our app pages) to send
        // same-origin-allow-popups so it can retain the popup handle, but the
        // helper page that loads inside the popup must be served bare — exactly
        // as it is from <project>.firebaseapp.com. Stamping COOP on the
        // returning handler document forces a browsing-context-group swap that
        // severs the opener's handle, so the SDK delivers the credential but
        // can never close the popup (it hangs blank).
        source: "/((?!__/|fbauth-proxy/).*)",
        headers: [
          {
            key: "Cross-Origin-Opener-Policy",
            value: "same-origin-allow-popups",
          },
          // Clickjacking defense-in-depth for app pages (notably /login and
          // the passkey ceremony). Same path exclusion as COOP: the Firebase
          // auth helper loads in a hidden iframe, so DENY must not reach
          // /__/ or /fbauth-proxy/ or the SDK breaks. frame-ancestors is the
          // modern equivalent; both are sent for older-browser coverage.
          {
            key: "X-Frame-Options",
            value: "DENY",
          },
          {
            key: "Content-Security-Policy",
            value: "frame-ancestors 'none'",
          },
        ],
      },
      {
        // `/__/auth/action` is rewritten to the local `/auth/action` page
        // above, not proxied to Firebase, but the route-protection
        // middleware's matcher excludes the whole `__/` namespace so its
        // response never passes through `addSecurityHeaders`. Give this one
        // real page the same set the middleware applies to every other
        // route, so it isn't the only page served without them.
        source: "/__/auth/action",
        headers: [
          {
            key: "Strict-Transport-Security",
            value: "max-age=31536000; includeSubDomains; preload",
          },
          {
            key: "X-Content-Type-Options",
            value: "nosniff",
          },
          {
            key: "Referrer-Policy",
            value: "strict-origin-when-cross-origin",
          },
          {
            // The microphone is this site's own, for dictating to a note;
            // no embedded frame gets it.
            key: "Permissions-Policy",
            value: "geolocation=(), microphone=(self), camera=()",
          },
          {
            key: "Content-Security-Policy",
            value: "frame-ancestors 'none'",
          },
        ],
      },
      {
        // Build assets (JS and CSS chunks). Pages get Permissions-Policy from
        // the route-protection middleware's `addSecurityHeaders`, but
        // proxy.ts passes /_next/static straight through without calling it,
        // so it is set here instead, with the middleware's value. It stays
        // off other file paths: a practice website's own pages are served on
        // file paths, and this policy is the app's, not theirs.
        source: "/_next/static/:path*",
        headers: [
          {
            key: "Permissions-Policy",
            value: "geolocation=(), microphone=(self), camera=()",
          },
        ],
      },
      {
        // HSTS and nosniff belong on every response: pages, build assets,
        // public-folder files, /_next/image and 404s alike. proxy.ts passes
        // every file path through without `addSecurityHeaders`, so this rule
        // is what reaches those. The proxied Firebase helper
        // (/__/auth/handler, /__/auth/iframe) is mirrored verbatim from
        // <project>.firebaseapp.com and must stay untouched, so it is excluded.
        source: "/((?!__/auth/(?:handler|iframe)).*)",
        headers: [
          {
            key: "Strict-Transport-Security",
            value: "max-age=31536000; includeSubDomains; preload",
          },
          {
            key: "X-Content-Type-Options",
            value: "nosniff",
          },
        ],
      },
    ];
  },
};

export default nextConfig;
