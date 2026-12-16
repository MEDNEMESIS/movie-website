const SITE_NAME = "Fena Tulabe";
const API_BASE = "/api";

let MOVIES = [];

// Pagination metadata from the server (so the client pager matches the backend).
let MOVIE_PAGINATION = { page: 1, pages: 1, total: 0, has_next: false, has_prev: false };

async function fetchMovies(page = 1) {
  try {
    const res = await fetch(`${API_BASE}/movies/?page=${page}`, {
      credentials: "same-origin",
      cache: "no-store",
    });
    // Logged-out requests are redirected to the login page, so only parse real JSON.
    if (!res.ok || !(res.headers.get("content-type") || "").includes("application/json")) {
      MOVIES = [];
      MOVIE_PAGINATION = { page: 1, pages: 1, total: 0, has_next: false, has_prev: false };
      return;
    }
    const data = await res.json();
    // Backend now returns { results, page, pages, total, has_next, has_prev }.
    // Fall back to raw array for backward compatibility.
    if (Array.isArray(data)) {
      MOVIES = data;
      MOVIE_PAGINATION = { page: 1, pages: 1, total: data.length, has_next: false, has_prev: false };
    } else {
      MOVIES = data.results || [];
      MOVIE_PAGINATION = {
        page: data.page || 1,
        pages: data.pages || 1,
        total: data.total || 0,
        has_next: Boolean(data.has_next),
        has_prev: Boolean(data.has_prev),
      };
    }
  } catch (error) {
    console.warn("Could not load movies from Django. Using an empty catalog.", error);
    MOVIES = [];
    MOVIE_PAGINATION = { page: 1, pages: 1, total: 0, has_next: false, has_prev: false };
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
