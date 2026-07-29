import os
import re

def rename_subtitles(directory):
    video_extensions = ['.mp4', '.mkv', '.avi']
    subtitle_extension = '.srt'
    episode_pattern = re.compile(r'\[(\d{2})\]')

    # Get list of video files and subtitle files
    video_files = [f for f in os.listdir(directory) if os.path.splitext(f)[1] in video_extensions]
    subtitle_files = [f for f in os.listdir(directory) if f.endswith(subtitle_extension)]

    for video_file in video_files:
        video_name, _ = os.path.splitext(video_file)
        video_match = episode_pattern.search(video_name)
        if video_match:
            video_episode = video_match.group(1)
            for subtitle_file in subtitle_files:
                subtitle_name, _ = os.path.splitext(subtitle_file)
                subtitle_match = episode_pattern.search(subtitle_name)
                if subtitle_match and subtitle_match.group(1) == video_episode:
                    new_subtitle_name = video_name + subtitle_extension
                    old_subtitle_path = os.path.join(directory, subtitle_file)
                    new_subtitle_path = os.path.join(directory, new_subtitle_name)
                    os.rename(old_subtitle_path, new_subtitle_path)
                    print(f"Renamed {subtitle_file} to {new_subtitle_name}")

# Specify the directory containing video and subtitle files
directory = r"\\192.168.10.45\共享文件夹\寒蝉\[VCB-Studio] Higurashi no Naku Koro ni\[VCB-Studio] 1 - Higurashi no Naku Koro ni [Ma10p_720p]"

# Rename subtitles to match video names
rename_subtitles(directory)

print("Subtitle renaming complete.")