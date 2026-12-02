# Mojo Labs Song Factory

A Windows desktop app for preparing backing tracks for live performance. Start with a YouTube URL for an approved download or attach a local audio file directly. Separate stems, build a drummer click, review timed lyrics and chords, and export a package for Stage Traxx on iPad.

## Install on Windows

1. Install Python 3.10 with the Windows `py` launcher. Install FFmpeg and FFprobe and put both on PATH. Use an FFmpeg build with libmp3lame for MP3 exports and rubberband for pitch correction.
2. From the project folder, run `.\setup.ps1 -Install` in PowerShell for CPU processing. On a supported NVIDIA PC, add `-Cuda` to install PyTorch with CUDA 12.6. The script creates a virtual environment and a desktop shortcut.
3. Open **Mojo Labs Song Factory** from the shortcut, or run `.\.venv\Scripts\python.exe gui.py`. Run `.\setup.ps1` to check the installation.

Use a Windows folder where you have write access. The app stores its library, media, and model caches in the project folder. The first run starts with an empty library. Demucs, Beat This, and Whisper can download model weights when needed.

With an NVIDIA GPU, use `-RoFormer` to install the optional separator environment. It also needs Python 3.12. Supply `BS-Roformer-SW.ckpt` and `BS-Roformer-SW.yaml` under `Models/roformer/` to enable RoFormer. The optional karaoke separation uses `Models/UVR/UVR_MDXNET_KARA_2.onnx`. Obtain model files from their respective providers under their own terms.

Local audio works without a YouTube key, yt-dlp or 4K Video Downloader+. For approved automated downloads, install a current [yt-dlp](https://github.com/yt-dlp/yt-dlp/releases) and follow its [JavaScript runtime setup](https://github.com/yt-dlp/yt-dlp/wiki/EJS). Song Factory checks `Tools/yt-dlp.exe` first, then PATH. Ranked YouTube searches use your own API key, saved in Windows Credential Manager. Attach recordings and charts you have permission to use.

## Prepare and export a song

1. Add a song and attach a recording. Click **Process selected** to prepare stems, click, timed lyrics and chords.
2. Adjust the mix in **Stem mixer**. Edit the chart in **Lyrics / chords / beats** and audition it in **Preview / QC**.
3. Choose **Settings → Stage Traxx export folder** to select an existing local folder, mapped drive or Windows network share. Without a selection, exports go to `iPadExports/` inside the project folder. Internal package revisions are prepared under `StageTraxxExports/`.
4. Choose **Export to Stage Traxx**. Import the numbered MP3s and timed chart from the song's folder. The default Main track carries backing on the left and click on the right. Review the routing before using it live.

## License

See [LICENSE](LICENSE) for the project source. Third-party tools, dependencies, model weights, recordings, custom click samples and charts have their own terms. This repository ships source code and uses a generated click by default.
