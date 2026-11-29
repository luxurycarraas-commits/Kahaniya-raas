import asyncio, json, os, random, subprocess, time, urllib.parse
import requests
import edge_tts

GEMINI_KEY = os.environ["GEMINI_API_KEY"]
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
TOPIC = os.environ.get("TOPIC", "").strip()
VOICE = os.environ.get("VOICE", "hi-IN-MadhurNeural")
PRIVACY = os.environ.get("PRIVACY", "private")  # private / unlisted / public
W, H, FPS = 1280, 720, 25
OUT = "out"
os.makedirs(OUT, exist_ok=True)


def run(cmd):
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def get_story():
    topic = TOPIC or (
        "हिंदू पौराणिक कथाओं की कोई एक रोचक और कम सुनी गई कहानी चुनो "
        f"(रैंडम नंबर {random.randint(1, 100000)})"
    )
    prompt = f"""तुम एक हिंदी यूट्यूब चैनल 'कहानियाँ राज' के लिए कहानीकार हो।
विषय: {topic}

ठीक 10 दृश्यों (scenes) में लगभग 5 मिनट की कहानी लिखो। हर दृश्य का narration लगभग 65-70 शब्द का हो, सरल हिंदी (देवनागरी) में, बोलने में अच्छा लगे ऐसा। पहले दृश्य में दिलचस्प शुरुआत और आख़िरी में सीख हो।
सिर्फ़ JSON दो, इस रूप में:
{{"title": "आकर्षक हिंदी शीर्षक", "description": "2-3 पंक्तियों का विवरण", "tags": ["..."],
"scenes": [{{"text": "narration हिंदी में", "image_prompt": "English में दृश्य का विवरण, बिना किसी लिखे हुए टेक्स्ट के"}}]}}
सभी image_prompt में एक जैसी शैली रखो: Indian devotional digital painting, vibrant colors, cinematic lighting, highly detailed."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_KEY}"
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 1.0},
    }
    for attempt in range(4):
        r = requests.post(url, json=body, timeout=180)
        if r.ok:
            text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(text)
        time.sleep(20 * (attempt + 1))
    r.raise_for_status()


def make_image(prompt, path, seed):
    q = urllib.parse.quote(prompt)
    url = f"https://image.pollinations.ai/prompt/{q}?width={W}&height={H}&nologo=true&seed={seed}"
    for attempt in range(6):
        try:
            r = requests.get(url, timeout=180)
            if r.ok and len(r.content) > 5000:
                open(path, "wb").write(r.content)
                return
        except requests.RequestException:
            pass
        time.sleep(15 * (attempt + 1))
    raise RuntimeError("Image generation failed: " + prompt[:60])


async def make_voice(text, path):
    await edge_tts.Communicate(text, VOICE, rate="-5%").save(path)


def duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", path], capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def make_clip(img, aud, out, i):
    dur = duration(aud) + 0.4
    frames = int(dur * FPS) + FPS
    # alternate zoom-in / zoom-out for variety
    if i % 2 == 0:
        z = "min(zoom+0.0007,1.25)"
    else:
        z = "if(eq(on,0),1.25,max(zoom-0.0007,1.0))"
    vf = (
        f"scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,"
        f"zoompan=z='{z}':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"s={W}x{H}:fps={FPS},format=yuv420p"
    )
    run(["ffmpeg", "-y", "-i", img, "-i", aud, "-vf", vf, "-t", f"{dur:.2f}",
         "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac",
         "-ar", "44100", "-ac", "2", out])


def upload_youtube(video, title, desc, tags):
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    creds = Credentials(
        None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"],
        client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"],
        token_uri="https://oauth2.googleapis.com/token",
    )
    yt = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {"title": title[:95], "description": desc, "tags": tags,
                    "categoryId": "24"},
        "status": {"privacyStatus": PRIVACY, "selfDeclaredMadeForKids": False},
    }
    req = yt.videos().insert(part="snippet,status", body=body,
                             media_body=MediaFileUpload(video, resumable=True))
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    print("Uploaded: https://youtu.be/" + resp["id"])


def main():
    story = get_story()
    scenes = story["scenes"]
    print("Title:", story["title"], "| scenes:", len(scenes))
    base_seed = random.randint(1, 10**6)
    clips = []
    for i, s in enumerate(scenes):
        img, aud, clip = f"{OUT}/s{i}.jpg", f"{OUT}/s{i}.mp3", f"{OUT}/s{i}.mp4"
        make_image(s["image_prompt"], img, base_seed + i)
        asyncio.run(make_voice(s["text"], aud))
        make_clip(img, aud, clip, i)
        clips.append(clip)
        print("scene", i + 1, "done")
        time.sleep(3)
    with open(f"{OUT}/list.txt", "w") as f:
        for c in clips:
            f.write(f"file '{os.path.basename(c)}'\n")
    final = f"{OUT}/final.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", f"{OUT}/list.txt",
         "-c", "copy", final])
    json.dump(story, open(f"{OUT}/story.json", "w"), ensure_ascii=False, indent=2)
    if os.environ.get("YT_REFRESH_TOKEN"):
        upload_youtube(final, story["title"], story.get("description", ""),
                       story.get("tags", []))
    else:
        print("YouTube secrets not set - skipping upload (download from Artifacts).")


if __name__ == "__main__":
    main()
  
