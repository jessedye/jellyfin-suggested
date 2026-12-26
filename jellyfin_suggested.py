#!/usr/bin/env python3
"""
Jellyfin Suggested - Creates personalized "Suggested For You" playlists for each Jellyfin user
based on their watch history and TMDB recommendations + similar content.
"""

import asyncio
import aiohttp
import os
import logging
from datetime import datetime
from typing import Optional
from dataclasses import dataclass

# Configure logging
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("JellyfinSuggested")

# Exclude non-scripted TV / documentary filler from suggestions
EXCLUDED_TMDB_GENRES = {10763, 10764, 10766, 10767}  # News, Reality, Soap, Talk


@dataclass
class Config:
    """Configuration loaded from environment variables."""
    jellyfin_url: str
    jellyfin_api_key: str
    tmdb_api_key: str
    playlist_name: str = "Suggested For You"
    max_watched_items: int = 20
    max_similar_per_item: int = 5
    max_playlist_items: int = 50
    min_tmdb_rating: float = 6.0
    min_tmdb_votes: int = 50
    request_timeout: int = 30

    @classmethod
    def from_env(cls) -> "Config":
        """Load configuration from environment variables."""
        jellyfin_url = os.getenv("JELLYFIN_URL", "").rstrip("/")
        jellyfin_api_key = os.getenv("JELLYFIN_API_KEY", "")
        tmdb_api_key = os.getenv("TMDB_API_KEY", "")

        if not all([jellyfin_url, jellyfin_api_key, tmdb_api_key]):
            raise ValueError(
                "Missing required environment variables. "
                "Please set JELLYFIN_URL, JELLYFIN_API_KEY, and TMDB_API_KEY"
            )

        return cls(
            jellyfin_url=jellyfin_url,
            jellyfin_api_key=jellyfin_api_key,
            tmdb_api_key=tmdb_api_key,
            playlist_name=os.getenv("PLAYLIST_NAME", "Suggested For You"),
            max_watched_items=int(os.getenv("MAX_WATCHED_ITEMS", "20")),
            max_similar_per_item=int(os.getenv("MAX_SIMILAR_PER_ITEM", "5")),
            max_playlist_items=int(os.getenv("MAX_PLAYLIST_ITEMS", "50")),
            min_tmdb_rating=float(os.getenv("MIN_TMDB_RATING", "6.0")),
            min_tmdb_votes=int(os.getenv("MIN_TMDB_VOTES", "50")),
            request_timeout=int(os.getenv("REQUEST_TIMEOUT", "30")),
        )


class JellyfinClient:
    """Client for interacting with Jellyfin API."""

    def __init__(self, config: Config, session: aiohttp.ClientSession):
        self.config = config
        self.session = session
        self.headers = {"Authorization": f"MediaBrowser Token=\"{config.jellyfin_api_key}\""}

    async def get_users(self) -> list[dict]:
        """Get all Jellyfin users."""
        url = f"{self.config.jellyfin_url}/Users"
        async with self.session.get(url, headers=self.headers) as resp:
            if resp.status == 200:
                return await resp.json()
            logger.error(f"Failed to get users: {resp.status}")
            return []

    async def get_virtual_folders(self) -> dict[str, str]:
        """Map library name -> ItemId."""
        url = f"{self.config.jellyfin_url}/Library/VirtualFolders"
        async with self.session.get(url, headers=self.headers) as resp:
            if resp.status == 200:
                data = await resp.json()
                return {v.get("Name", ""): v.get("ItemId", "") for v in data if v.get("ItemId")}
            logger.warning(f"Failed to get virtual folders: {resp.status}")
            return {}

    async def get_watched_items(
        self, user_id: str, media_type: str, limit: Optional[int] = None, parent_id: Optional[str] = None
    ) -> list[dict]:
        """Get recently watched items for a user."""
        url = f"{self.config.jellyfin_url}/Users/{user_id}/Items"
        params = {
            "isPlayed": "true",
            "sortBy": "DatePlayed",
            "sortOrder": "Descending",
            "recursive": "true",
            "includeItemTypes": media_type,
            "CollapseBoxSetItems": "false",
            "fields": "ProviderIds",
        }
        if limit is not None:
            params["limit"] = str(limit)
        if parent_id:
            params["parentId"] = parent_id
        async with self.session.get(url, headers=self.headers, params=params) as resp:
            if resp.status == 200:
                data = await resp.json()
                return data.get("Items", [])
            logger.error(f"Failed to get watched {media_type}: {resp.status}")
            return []

    async def get_library_items(self, media_type: str, parent_id: Optional[str] = None) -> dict[int, dict]:
        """Get all items in canonical library indexed by TMDB ID (without collapsing BoxSets)."""
        url = f"{self.config.jellyfin_url}/Items"
        params = {
            "recursive": "true",
            "includeItemTypes": media_type,
            "CollapseBoxSetItems": "false",
            "fields": "ProviderIds",
        }
        if parent_id:
            params["parentId"] = parent_id
        async with self.session.get(url, headers=self.headers, params=params) as resp:
            if resp.status == 200:
                data = await resp.json()
                items = {}
                for item in data.get("Items", []):
                    tmdb_id = (item.get("ProviderIds") or {}).get("Tmdb")
                    if tmdb_id and str(tmdb_id).isdigit():
                        items[int(tmdb_id)] = item
                return items
            logger.error(f"Failed to get library items: {resp.status}")
            return {}

    async def get_user_playlists(self, user_id: str) -> list[dict]:
        """Get playlists for a user."""
        url = f"{self.config.jellyfin_url}/Users/{user_id}/Items"
        params = {
            "includeItemTypes": "Playlist",
            "recursive": "true",
        }
        async with self.session.get(url, headers=self.headers, params=params) as resp:
            if resp.status == 200:
                data = await resp.json()
                return data.get("Items", [])
            return []

    async def create_playlist(self, user_id: str, name: str, item_ids: list[str]) -> Optional[str]:
        """Create a new playlist."""
        url = f"{self.config.jellyfin_url}/Playlists"
        params = {
            "userId": user_id,
            "name": name,
            "ids": ",".join(item_ids),
            "mediaType": "Mixed",
        }
        async with self.session.post(url, headers=self.headers, params=params) as resp:
            if resp.status == 200:
                data = await resp.json()
                return data.get("Id")
            logger.error(f"Failed to create playlist: {resp.status}")
            return None

    async def get_playlist_items(self, playlist_id: str, user_id: str) -> list[dict]:
        """Get items in a playlist."""
        url = f"{self.config.jellyfin_url}/Playlists/{playlist_id}/Items"
        params = {"userId": user_id}
        async with self.session.get(url, headers=self.headers, params=params) as resp:
            if resp.status == 200:
                data = await resp.json()
                return data.get("Items", [])
            return []

    async def clear_playlist(self, playlist_id: str, user_id: str, item_ids: list[str]) -> bool:
        """Remove items from a playlist, in batches.

        A single DELETE with every entry id in the query string exceeds the
        server URI limit once a playlist passes a few hundred entries (observed:
        a 168 KB request line that the server rejects), so the clear silently
        fails and the playlist grows ~50 entries per run until the home-screen
        section query materializes thousands of items and times out.
        """
        if not item_ids:
            return True
        ok = True
        batch_size = 100
        for i in range(0, len(item_ids), batch_size):
            chunk = item_ids[i:i + batch_size]
            url = f"{self.config.jellyfin_url}/Playlists/{playlist_id}/Items"
            params = {"userId": user_id, "entryIds": ",".join(chunk)}
            async with self.session.delete(url, headers=self.headers, params=params) as resp:
                if resp.status != 204:
                    logger.warning(f"clear_playlist batch at offset {i} failed: {resp.status}")
                    ok = False
        return ok

    async def add_to_playlist(self, playlist_id: str, user_id: str, item_ids: list[str]) -> bool:
        """Add items to a playlist."""
        if not item_ids:
            return True
        url = f"{self.config.jellyfin_url}/Playlists/{playlist_id}/Items"
        params = {"userId": user_id, "ids": ",".join(item_ids)}
        async with self.session.post(url, headers=self.headers, params=params) as resp:
            return resp.status == 204

    async def get_playlist_count(self, playlist_id: str, user_id: str) -> int:
        """Total entries in a playlist (cheap: limit=1, read TotalRecordCount)."""
        url = f"{self.config.jellyfin_url}/Playlists/{playlist_id}/Items"
        params = {"userId": user_id, "limit": 1}
        async with self.session.get(url, headers=self.headers, params=params) as resp:
            if resp.status == 200:
                return (await resp.json()).get("TotalRecordCount", 0)
            return 0

    async def get_series_episode_count(self, series_id: str, user_id: str) -> Optional[int]:
        # Episode count of a series (cheap: limit=1, read TotalRecordCount).
        # Returns None on failure so the caller can skip the series rather
        # than overshoot the playlist cap.
        url = f"{self.config.jellyfin_url}/Users/{user_id}/Items"
        params = {"parentId": series_id, "includeItemTypes": "Episode", "recursive": "true", "limit": 1}
        async with self.session.get(url, headers=self.headers, params=params) as resp:
            if resp.status == 200:
                return (await resp.json()).get("TotalRecordCount")
            return None

    async def refresh_homescreen_cache(self):
        """Refresh CollectionSections cache and bust HomeScreenSections cache."""
        try:
            async with self.session.get(f"{self.config.jellyfin_url}/ScheduledTasks", headers=self.headers) as resp:
                if resp.status == 200:
                    for t in await resp.json():
                        name = (t.get("Name") or "").lower()
                        if "collection" in name and "section" in name and t.get("Id"):
                            async with self.session.post(
                                f"{self.config.jellyfin_url}/ScheduledTasks/Running/" + t["Id"],
                                headers=self.headers,
                            ):
                                pass
            async with self.session.post(f"{self.config.jellyfin_url}/HomeScreen/BustCache", headers=self.headers):
                pass
        except Exception as e:
            logger.debug(f"HomeScreen cache refresh skipped: {e}")


class TMDbClient:
    """Client for interacting with TMDB API."""

    BASE_URL = "https://api.themoviedb.org/3"

    def __init__(self, config: Config, session: aiohttp.ClientSession):
        self.config = config
        self.session = session
        self._cache: dict[tuple[str, int], list[dict]] = {}

    async def _fetch_endpoint(self, endpoint: str, tmdb_id: int, suffix: str) -> list[dict]:
        url = f"{self.BASE_URL}/{endpoint}/{tmdb_id}/{suffix}"
        params = {"api_key": self.config.tmdb_api_key, "language": "en-US"}
        try:
            async with self.session.get(url, params=params) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data.get("results", [])
                return []
        except Exception as e:
            logger.error(f"Error getting {suffix} for {endpoint}/{tmdb_id}: {e}")
            return []

    async def get_candidates(self, tmdb_id: int, media_type: str) -> list[dict]:
        """Get TMDB recommendations (preferred) + similar titles, cached across users."""
        key = (media_type, tmdb_id)
        if key in self._cache:
            return self._cache[key]

        endpoint = "movie" if media_type == "Movie" else "tv"
        recs, sims = await asyncio.gather(
            self._fetch_endpoint(endpoint, tmdb_id, "recommendations"),
            self._fetch_endpoint(endpoint, tmdb_id, "similar"),
        )

        merged = []
        seen = set()
        for source, items in (("rec", recs), ("sim", sims)):
            for item in items:
                tid = item.get("id")
                if not tid or tid in seen:
                    continue
                if set(item.get("genre_ids") or []) & EXCLUDED_TMDB_GENRES:
                    continue
                vote_avg = item.get("vote_average") or 0
                vote_count = item.get("vote_count") or 0
                if vote_avg >= self.config.min_tmdb_rating and vote_count >= self.config.min_tmdb_votes:
                    seen.add(tid)
                    merged.append({
                        "id": tid,
                        "title": item.get("title") or item.get("name"),
                        "vote_average": float(vote_avg),
                        "source": source,
                    })

        self._cache[key] = merged
        return merged


class PlaylistGenerator:
    """Generates personalized playlists for Jellyfin users."""

    def __init__(self, config: Config):
        self.config = config
        self.jellyfin: Optional[JellyfinClient] = None
        self.tmdb: Optional[TMDbClient] = None
        self.movies_pid: Optional[str] = None
        self.shows_pid: Optional[str] = None

    async def run(self):
        """Main entry point to generate playlists for all users."""
        timeout = aiohttp.ClientTimeout(total=self.config.request_timeout)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            self.jellyfin = JellyfinClient(self.config, session)
            self.tmdb = TMDbClient(self.config, session)

            vfs = await self.jellyfin.get_virtual_folders()
            self.movies_pid = vfs.get("Movies")
            self.shows_pid = vfs.get("Shows")

            # Get canonical library content indexed by TMDB ID
            logger.info("Fetching library content...")
            movie_library = await self.jellyfin.get_library_items("Movie", self.movies_pid)
            series_library = await self.jellyfin.get_library_items("Series", self.shows_pid)
            logger.info(f"Found {len(movie_library)} movies and {len(series_library)} series in library")

            users = await self.jellyfin.get_users()
            logger.info(f"Processing {len(users)} users...")

            for user in users:
                await self.process_user(user, movie_library, series_library)

            await self.jellyfin.refresh_homescreen_cache()

    async def process_user(self, user: dict, movie_library: dict, series_library: dict):
        """Generate playlist for a single user."""
        user_id = user["Id"]
        user_name = user["Name"]
        logger.info(f"Processing user: {user_name}")

        # Fetch all watched movies (to exclude all watched, seed with most recent)
        all_watched_movies = await self.jellyfin.get_watched_items(user_id, "Movie", limit=500, parent_id=self.movies_pid)
        watched_movies = all_watched_movies[: self.config.max_watched_items]

        # Fetch recently watched episodes (wider window so binge-watching 1 show does not hide others)
        ep_limit = max(self.config.max_watched_items * 20, 300)
        watched_episodes = await self.jellyfin.get_watched_items(user_id, "Episode", limit=ep_limit, parent_id=self.shows_pid)
        # Also include fully played series
        fully_played_series = await self.jellyfin.get_watched_items(user_id, "Series", limit=200, parent_id=self.shows_pid)

        series_by_id = {item["Id"]: item for item in series_library.values()}
        seen_series_ids = set()
        unique_series = []
        for episode in watched_episodes:
            sid = episode.get("SeriesId")
            if sid and sid not in seen_series_ids:
                seen_series_ids.add(sid)
                sinfo = series_by_id.get(sid) or await self.get_series_info(user_id, sid)
                if sinfo:
                    unique_series.append(sinfo)
        for s in fully_played_series:
            sid = s.get("Id")
            if sid and sid not in seen_series_ids:
                seen_series_ids.add(sid)
                unique_series.append(s)

        seed_series = unique_series[: self.config.max_watched_items]
        logger.info(
            f"  Found {len(watched_movies)} recent watched movies ({len(all_watched_movies)} total), "
            f"{len(seed_series)} recent watched series ({len(unique_series)} total)"
        )

        watched_movie_tmdbs = set()
        for movie in all_watched_movies:
            tid = (movie.get("ProviderIds") or {}).get("Tmdb")
            if tid and str(tid).isdigit():
                watched_movie_tmdbs.add(int(tid))

        watched_series_tmdbs = set()
        for s in unique_series:
            tid = (s.get("ProviderIds") or {}).get("Tmdb")
            if tid and str(tid).isdigit():
                watched_series_tmdbs.add(int(tid))

        # Aggregate suggestions across watched movies & series (filter against library BEFORE capping per seed)
        by_jf_id: dict[str, dict] = {}

        def record_hit(jellyfin_item: dict, mtype: str, cand: dict):
            jid = jellyfin_item["Id"]
            rec_bonus = 0.5 if cand["source"] == "rec" else 0.0
            if jid not in by_jf_id:
                by_jf_id[jid] = {
                    "Id": jid,
                    "Name": jellyfin_item["Name"],
                    "Type": mtype,
                    "BaseScore": cand["vote_average"],
                    "RecBonus": rec_bonus,
                    "Hits": 1,
                }
            else:
                entry = by_jf_id[jid]
                entry["Hits"] += 1
                entry["RecBonus"] = max(entry["RecBonus"], rec_bonus)
                entry["BaseScore"] = max(entry["BaseScore"], cand["vote_average"])

        for movie in watched_movies:
            tid = (movie.get("ProviderIds") or {}).get("Tmdb")
            if not tid or not str(tid).isdigit():
                continue
            candidates = await self.tmdb.get_candidates(int(tid), "Movie")
            added_for_seed = 0
            for c in candidates:
                if c["id"] in movie_library and c["id"] not in watched_movie_tmdbs:
                    record_hit(movie_library[c["id"]], "Movie", c)
                    added_for_seed += 1
                    if added_for_seed >= self.config.max_similar_per_item:
                        break

        for series in seed_series:
            tid = (series.get("ProviderIds") or {}).get("Tmdb")
            if not tid or not str(tid).isdigit():
                continue
            candidates = await self.tmdb.get_candidates(int(tid), "Series")
            added_for_seed = 0
            for c in candidates:
                if c["id"] in series_library and c["id"] not in watched_series_tmdbs:
                    record_hit(series_library[c["id"]], "Series", c)
                    added_for_seed += 1
                    if added_for_seed >= self.config.max_similar_per_item:
                        break

        suggested_items = []
        for entry in by_jf_id.values():
            # Reward titles recommended by multiple watched items + TMDB /recommendations
            overlap_bonus = min(entry["Hits"] - 1, 4) * 0.4
            entry["Score"] = round(entry["BaseScore"] + entry["RecBonus"] + overlap_bonus, 2)
            suggested_items.append(entry)

        suggested_items.sort(key=lambda x: (x["Score"], x["Hits"], x["BaseScore"]), reverse=True)
        suggested_items = suggested_items[: self.config.max_playlist_items]

        logger.info(f"  Found {len(suggested_items)} suggestions")
        if suggested_items:
            await self.update_playlist(user_id, user_name, suggested_items)

    async def get_series_info(self, user_id: str, series_id: str) -> Optional[dict]:
        """Get series info including provider IDs."""
        url = f"{self.config.jellyfin_url}/Users/{user_id}/Items/{series_id}"
        params = {"fields": "ProviderIds"}
        async with self.jellyfin.session.get(url, headers=self.jellyfin.headers, params=params) as resp:
            if resp.status == 200:
                return await resp.json()
            return None

    async def update_playlist(self, user_id: str, user_name: str, items: list[dict]):
        """Create or update the suggestions playlist for a user."""
        playlist_name = self.config.playlist_name
        playlists = await self.jellyfin.get_user_playlists(user_id)

        existing_playlist = None
        for p in playlists:
            if p["Name"] == playlist_name:
                existing_playlist = p
                break

        item_ids = [item["Id"] for item in items]

        if existing_playlist:
            playlist_id = existing_playlist["Id"]
            logger.info(f"  Updating existing playlist for {user_name}")
            current_items = await self.jellyfin.get_playlist_items(playlist_id, user_id)
            if current_items:
                # Dedupe before batching: the playlist accumulates the same item once
                # per daily run (the clear used to fail), and a batch containing an id
                # another batch already removed makes the whole batch 404. One DELETE
                # removes every occurrence, so unique ids clear it in a single pass.
                entry_ids = list(dict.fromkeys(item["PlaylistItemId"] for item in current_items))
                await self.jellyfin.clear_playlist(playlist_id, user_id, entry_ids)
            # Add one at a time in score order and stop at the cap: the add
            # endpoint expands each Series into all of its episodes, so a single
            # bulk add of ~50 suggestions (mostly Series) balloons the playlist to
            # thousands of entries and makes the home-screen section query time out.
            added = 0
            for item in items:
                if added >= self.config.max_playlist_items:
                    break
                # A Series expands into all its episodes on add, so reserve its
                # whole episode count up front; skip it (and keep trying smaller
                # items) rather than overshoot MAX_PLAYLIST_ITEMS.
                cost = 1
                if item.get("Type") == "Series":
                    cost = await self.jellyfin.get_series_episode_count(item["Id"], user_id)
                    if cost is None:
                        continue
                if added + cost > self.config.max_playlist_items:
                    continue
                await self.jellyfin.add_to_playlist(playlist_id, user_id, [item["Id"]])
                added += cost
            final_count = added
        else:
            logger.info(f"  Creating new playlist for {user_name}")
            new_id = await self.jellyfin.create_playlist(user_id, playlist_name, item_ids)
            final_count = await self.jellyfin.get_playlist_count(new_id, user_id) if new_id else len(item_ids)

        logger.info(f"  Playlist updated with {final_count} items (cap {self.config.max_playlist_items})")
        for item in items[:5]:
            logger.info("    - %s (%s, score: %.1f, hits: %d)", item["Name"], item["Type"], item["Score"], item["Hits"])
        if len(items) > 5:
            logger.info(f"    ... and {len(items) - 5} more")


async def main():
    """Main entry point."""
    logger.info("=" * 60)
    logger.info("Jellyfin Suggested - Personalized Playlist Generator")
    logger.info(f"Started at {datetime.now().isoformat()}")
    logger.info("=" * 60)

    try:
        config = Config.from_env()
        generator = PlaylistGenerator(config)
        await generator.run()
        logger.info("Completed successfully!")
    except ValueError as e:
        logger.error(str(e))
        raise SystemExit(1)
    except Exception as e:
        logger.error(f"Unexpected error: {e}")
        raise


if __name__ == "__main__":
    asyncio.run(main())
