import re
import os

# Function to convert ASS time format to SRT time format
def convert_time(ass_time):
    parts = ass_time.split(':')
    hours = int(parts[0])
    minutes = int(parts[1])
    seconds, milliseconds = map(float, parts[2].split('.'))
    milliseconds = int(milliseconds * 1000)
    return f"{hours:02}:{minutes:02}:{int(seconds):02},{milliseconds:03}"

# Function to convert ASS to SRT
def ass_to_srt(ass_content):
    srt_content = []
    dialogue_pattern = re.compile(r"Dialogue: \d,(\d+:\d+:\d+\.\d+),(\d+:\d+:\d+\.\d+),.*?,(.*?),")
    index = 1

    for line in ass_content.splitlines():
        match = dialogue_pattern.match(line)
        if match:
            start_time = convert_time(match.group(1))
            end_time = convert_time(match.group(2))
            text = match.group(3).replace('\\N', '\n')
            srt_content.append(f"{index}\n{start_time} --> {end_time}\n{text}\n")
            index += 1

    return '\n'.join(srt_content)

# Function to process all ASS files in a directory
def process_directory(directory):
    for filename in os.listdir(directory):
        if filename.endswith(".ass"):
            ass_filepath = os.path.join(directory, filename)
            with open(ass_filepath, 'r', encoding='utf-8') as ass_file:
                ass_content = ass_file.read()
            srt_content = ass_to_srt(ass_content)
            srt_filepath = os.path.join(directory, filename.replace('.ass', '.srt'))
            with open(srt_filepath, 'w', encoding='utf-8') as srt_file:
                srt_file.write(srt_content)
            print(f"Converted {filename} to {filename.replace('.ass', '.srt')}")

# Specify the directory containing ASS files
directory = "e:/python脚本/ass_files"

# Process the directory
process_directory(directory)

print("Batch conversion complete.")