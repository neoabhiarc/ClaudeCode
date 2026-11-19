# clip-watcher

Watches a live Twitch channel, and when chat explodes, cuts a vertical (9:16) clip with subtitles.

```bash
# install
sudo apt install ffmpeg          # or: brew install ffmpeg
pip install streamlink openai-whisper

./watch.sh <twitch_channel>              # busy chat
./watch.sh <twitch_channel> --min 5      # quiet chat
./watch.sh <twitch_channel> -v           # print every 10 s bucket (tune thresholds)
```

How it works
1. `streamlink | ffmpeg` records the stream into 10 s chunks in `rec/`, each named by its wall-clock start time.
2. Chat is read anonymously over IRC (`irc.chat.twitch.tv:6667`, `NICK justinfan…`, no token).
3. Messages are counted in 10 s buckets. A spike is `>= 2.5 x median(last 3 min)` **and** `>= --min`. Spikes inside the previous clip's window are skipped, so one moment gives one clip.
4. For each spike, ffmpeg cuts 20 s before + 10 s after, center-cropped to 1080x1920, into `clips/`.
5. Whisper (model loaded once, in the background) writes `clips/<clip>.srt`.

Options: `--mult 2.5 --min 15 --before 20 --after 10 --model base --lang en --quality best --keep-min 0`
(`--keep-min 60` deletes recording chunks older than an hour; recording at source quality takes several GB an hour.)

Notes
- It only works while the channel is live, and needs ~90 s of chat history before it fires.
- Only clip streamers who allow it, and credit them when you post.
