# Atlas Music (`plugins/spotify`)

Spotify Connect (`raspotify`) & Spotify Web API client for Atlas OS.

- **Playback**: Uses `raspotify` (`librespot`) routing into PipeWire (`pipewire-pulse`), so paired Bluetooth speakers become the active output automatically. A Spotify **Premium** account is required for Spotify Connect playback.
- **Control & Library**: Controlled via the Spotify Web API with **OAuth 2.0 PKCE**. Access and refresh tokens are encrypted and stored inside `atlas.secrets.core.SecretsManager`.
- **Lyrics**: Synced timestamped lyrics fetched from **LRCLIB** (`lrclib.net`) with live line highlighting and full-screen view.
- **Screens**: `Home`, `Search`, `Library`, `Playlists`, `Queue`, `Devices` (Spotify Connect + Bluetooth speakers), and `Now Playing` with full-screen synced lyrics.
- **AI Tools**: `spotify_play`, `spotify_pause`, `spotify_skip`, `spotify_search`, `spotify_queue`, `spotify_volume`, and `spotify_whats_playing`.
- **Design**: Built strictly with Atlas OS (`AtlasUI`) slate/cyan visual identity without imitating Spotify branding.
