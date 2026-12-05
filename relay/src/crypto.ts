// Password hashes and device tokens, with the Web Crypto API built into Workers.
//
// Passwords: PBKDF2-SHA256 with a random 16-byte salt, stored as
// "pbkdf2_sha256$<iterations>$<salt>$<hash>" (base64url). 100,000 iterations is the most the
// Workers runtime allows. The iteration count is stored in each hash, so a later change of the
// default still checks old hashes. TODO(security): the mentor reviews this choice (docs/SYNC.md).
//
// Device tokens: 32 random bytes, base64url. Only their SHA-256 is stored.

export const DEFAULT_ITERATIONS = 100_000;
const encoder = new TextEncoder();

function b64url(bytes: Uint8Array): string {
  let text = "";
  for (const b of bytes) text += String.fromCharCode(b);
  return btoa(text).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function fromB64url(text: string): Uint8Array {
  const plain = atob(text.replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(plain, (c) => c.charCodeAt(0));
}

async function derive(secret: string, salt: Uint8Array, iterations: number): Promise<Uint8Array> {
  const key = await crypto.subtle.importKey("raw", encoder.encode(secret), "PBKDF2", false, [
    "deriveBits",
  ]);
  const bits = await crypto.subtle.deriveBits(
    { name: "PBKDF2", hash: "SHA-256", salt, iterations },
    key,
    256,
  );
  return new Uint8Array(bits);
}

function same(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false;
  return crypto.subtle.timingSafeEqual(a, b);
}

export async function hashPassword(secret: string, iterations = DEFAULT_ITERATIONS): Promise<string> {
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const hash = await derive(secret, salt, iterations);
  return `pbkdf2_sha256$${iterations}$${b64url(salt)}$${b64url(hash)}`;
}

// A made-up hash checked when the hospital or person is unknown, so a wrong name takes as long
// to refuse as a wrong password.
const DECOY = "pbkdf2_sha256$1000$AAAAAAAAAAAAAAAAAAAAAA$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA";

export async function checkPassword(secret: string, stored: string | null): Promise<boolean> {
  const [scheme, rounds, salt, hash] = (stored ?? DECOY).split("$");
  const iterations = Number(rounds);
  if (scheme !== "pbkdf2_sha256" || !Number.isInteger(iterations) || iterations < 1) return false;
  const derived = await derive(secret, fromB64url(salt), Math.min(iterations, DEFAULT_ITERATIONS));
  return same(derived, fromB64url(hash)) && stored !== null;
}

export function newToken(): string {
  return b64url(crypto.getRandomValues(new Uint8Array(32)));
}

export async function sha256(text: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", encoder.encode(text));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}
