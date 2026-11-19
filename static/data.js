const SITE_NAME = "Fena Tulabe";
const API_BASE = "/api";

let MOVIES = [];

async function fetchMovies() {
  try {
    const res = await fetch(`${API_BASE}/movies/`, { credentials: "same-origin", cache: "no-store" });
    // Logged-out requests are redirected to the login page, so only parse real JSON.
    if (!res.ok || !(res.headers.get("content-type") || "").includes("application/json")) {
      MOVIES = [];
      return;
    }
    const data = await res.json();
    MOVIES = Array.isArray(data) ? data : [];
  } catch (error) {
    console.warn("Could not load movies from Django. Using an empty catalog.", error);
    MOVIES = [];
  }
}

function getMovie(id) {
  return MOVIES.find((m) => m.id === id) || MOVIES[0];
}

function moviesByTag(tag) {
  return MOVIES.filter((m) => (m.tags || []).includes(tag));
}

function moviesByType(type) {
  return MOVIES.filter((m) => m.type === type);
}

function searchMovies(query) {
  const q = (query || "").trim().toLowerCase();
  if (!q) return [];
  return MOVIES.filter((m) => {
    const hay = [m.title, m.desc, m.year, ...(m.genre || [])].join(" ").toLowerCase();
    return hay.includes(q);
  });
}
