"""Generates one image with the agy CLI (Antigravity): the only way an unattended implementer
may run agy. The caller gives a prompt file and an output folder, both inside the current
worktree, and nothing else. The script builds the agy command itself, with fixed options and
no shell, makes one call and never retries (the image quota is scarce).

    python3 <kit>/scripts/agy_image.py --prompt-file <file> --out-dir <folder>

agy saves the image under ~/.gemini/antigravity-cli/brain/<conversation>/, never where it is
asked: the script copies each new image from there into the output folder and prints its
path. Exit codes: 0 done, 1 refused or failed, 3 image quota spent (the reset time is printed).
"""
import kit

import argparse
import os
import re
import shutil
import sys

EXIT_QUOTA = 3
PRINT_TIMEOUT = '10m'
RUN_TIMEOUT_SECONDS = 11 * 60
IMAGE_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.webp')
BRAIN_DIR = os.path.join('~', '.gemini', 'antigravity-cli', 'brain')
# The only sentence agy gets. The prompt file's path is plain text in it.
INSTRUCTION = ('Read the file {path} and follow it to generate one image. Use your image generation '
               'tool exactly once, with no retry. Run no shell command.')


def resolve_inside(root, value, what):
    """The real path of 'value' (symbolic links and '..' resolved), refused unless it is inside
    'root'. A value that starts with '-' or holds a control character is refused."""
    if not value or value.startswith('-') or re.search(r'[\x00-\x1f\x7f]', value):
        raise kit.KitError('{} {!r} is not a plain path.'.format(what, value))
    real_root = os.path.realpath(root)
    path = os.path.realpath(os.path.join(real_root, value))
    if path != real_root and not path.startswith(real_root.rstrip(os.sep) + os.sep):
        raise kit.KitError('{} {!r} is outside the worktree.'.format(what, value))
    return path


def build_command(prompt_path):
    """The agy argument list: fixed options, the fixed sentence, nothing from the caller."""
    return ['agy', '-p', INSTRUCTION.format(path=prompt_path), '--mode', 'accept-edits',
            '--print-timeout', PRINT_TIMEOUT]


def list_images(brain):
    found = set()
    for folder, _, names in os.walk(brain):
        for name in names:
            if name.lower().endswith(IMAGE_EXTENSIONS):
                found.add(os.path.join(folder, name))
    return found


def generate_image(prompt_file, out_dir, root=None, brain=None):
    """Runs agy once and returns the paths of the images copied into 'out_dir'. Raises
    kit.KitError when something is refused or fails, and QuotaError when the quota is spent."""
    root = root or os.getcwd()
    prompt_path = resolve_inside(root, prompt_file, 'The prompt file')
    out_path = resolve_inside(root, out_dir, 'The output folder')
    if not os.path.isfile(prompt_path):
        raise kit.KitError('The prompt file {} does not exist.'.format(prompt_file))
    if not shutil.which('agy'):
        raise kit.KitError('agy not found on PATH: images cannot be generated here.')
    brain = os.path.expanduser(brain or BRAIN_DIR)
    before = list_images(brain)
    result = kit.run(build_command(prompt_path), cwd=root, timeout=RUN_TIMEOUT_SECONDS)
    text = result.out + '\n' + result.err
    if re.search(r'ResourceExhausted|HTTP 429', text):
        raise QuotaError(text.strip())
    if not result.ok:
        raise kit.KitError('agy failed with exit code {}. {}'.format(result.code, text.strip()))
    new = sorted(list_images(brain) - before)
    if not new:
        raise kit.KitError('agy made no image. {}'.format(text.strip()))
    os.makedirs(out_path, exist_ok=True)
    copied = []
    for source in new:
        conversation = os.path.basename(os.path.dirname(source))
        target = os.path.join(out_path, '{}_{}'.format(conversation, os.path.basename(source)))
        shutil.copyfile(source, target)
        copied.append(target)
    return copied


class QuotaError(kit.KitError):
    """agy answered that the image quota is spent; the message holds its text and reset time."""


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Generates one image with agy, once, without retry.')
    parser.add_argument('--prompt-file', required=True)
    parser.add_argument('--out-dir', required=True)
    args = parser.parse_args(argv)
    try:
        for path in generate_image(args.prompt_file, args.out_dir):
            print(path)
    except QuotaError as error:
        print('Image quota spent (external tool quota): {}'.format(error), file=sys.stderr)
        return EXIT_QUOTA
    except kit.KitError as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
