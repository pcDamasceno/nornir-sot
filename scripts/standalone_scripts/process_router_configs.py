#!/usr/bin/env python3
"""
Router Configuration File Processor

This script processes router configuration files by:
1. Finding all files starting with a router name in a source folder
2. Using the oldest file as the base
3. Comparing subsequent files (ordered by date) against the base
4. Only copying files with modifications to a destination folder
5. Updating the base file when changes are detected
"""

import os
import sys
import shutil
from pathlib import Path
from datetime import datetime
from typing import List, Tuple
import click

# Import the DiffAnalyzer from the existing service
from dbcli import DiffAnalyzer


def get_files_by_router(source_folder: str, router_name: str) -> List[Tuple[Path, float]]:
    """
    Get all files starting with router_name in source_folder, sorted by modification time.

    Args:
        source_folder: Path to the folder containing configuration files
        router_name: Name of the router to search for

    Returns:
        List of tuples (file_path, modification_time) sorted by time (oldest first)
    """
    source_path = Path(source_folder)

    if not source_path.exists():
        raise FileNotFoundError(f"Source folder not found: {source_folder}")

    # Find all files starting with router_name
    files_with_times = []
    pattern = f"{router_name}*"

    for file_path in source_path.glob(pattern):
        if file_path.is_file():
            mtime = file_path.stat().st_mtime
            files_with_times.append((file_path, mtime))

    # Sort by modification time (oldest first)
    files_with_times.sort(key=lambda x: x[1])

    return files_with_times


def read_file_content(file_path: Path) -> str:
    """
    Read the content of a file.

    Args:
        file_path: Path to the file

    Returns:
        File content as string
    """
    try:
        with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
            return f.read()
    except Exception as e:
        raise IOError(f"Error reading file {file_path}: {str(e)}")


def has_modifications(base_file: Path, compare_file: Path) -> Tuple[bool, dict]:
    """
    Check if compare_file has modifications compared to base_file using DiffAnalyzer.

    Args:
        base_file: The base configuration file
        compare_file: The file to compare against the base

    Returns:
        Tuple of (has_changes: bool, statistics: dict)
    """
    base_content = read_file_content(base_file)
    compare_content = read_file_content(compare_file)

    # Create DiffAnalyzer instance
    analyzer = DiffAnalyzer(
        base_content,
        compare_content,
        file1_name=base_file.name,
        file2_name=compare_file.name
    )

    # Get statistics
    stats = analyzer.get_statistics()

    # Check if there are any changes
    has_changes = (stats['changes'] > 0 or
                   stats['additions'] > 0 or
                   stats['deletions'] > 0)

    return has_changes, stats


def copy_file_to_destination(source_file: Path, destination_folder: str) -> Path:
    """
    Copy a file to the destination folder.

    Args:
        source_file: Path to the source file
        destination_folder: Path to the destination folder

    Returns:
        Path to the copied file
    """
    dest_path = Path(destination_folder)
    dest_path.mkdir(parents=True, exist_ok=True)

    dest_file = dest_path / source_file.name
    shutil.copy2(source_file, dest_file)

    return dest_file


def format_timestamp(timestamp: float) -> str:
    """Format a Unix timestamp to a readable string."""
    return datetime.fromtimestamp(timestamp).strftime('%Y-%m-%d %H:%M:%S')


def process_router_configs(router_name: str, source_folder: str, destination_folder: str, verbose: bool = False):
    """
    Main processing function.

    Args:
        router_name: Name of the router
        source_folder: Folder containing configuration files
        destination_folder: Folder to copy modified files to
        verbose: If True, print detailed statistics
    """
    print(f"Processing configuration files for router: {router_name}")
    print(f"Source folder: {source_folder}")
    print(f"Destination folder: {destination_folder}")
    print("-" * 80)

    # Get all files for this router
    files = get_files_by_router(source_folder, router_name)

    if not files:
        print(f"No files found starting with '{router_name}' in {source_folder}")
        return

    print(f"Found {len(files)} file(s) for {router_name}\n")

    # The oldest file is our base
    base_file, base_time = files[0]
    print(f"Base file: {base_file.name} ({format_timestamp(base_time)})")

    # Copy base file to destination
    copied_base = copy_file_to_destination(base_file, destination_folder)
    print(f"✓ Copied base file to: {copied_base}\n")

    # Process remaining files
    for i, (current_file, current_time) in enumerate(files[1:], start=2):
        print(f"[{i}/{len(files)}] Comparing: {current_file.name} ({format_timestamp(current_time)})")

        # Check for modifications
        has_changes, stats = has_modifications(base_file, current_file)

        if verbose:
            print(f"    Statistics:")
            print(f"      - Similarity: {stats['similarity_ratio']:.2%}")
            print(f"      - Changes: {stats['changes']}")
            print(f"      - Additions: {stats['additions']}")
            print(f"      - Deletions: {stats['deletions']}")

        if not has_changes:
            print(f"    → No modifications found. Skipping.\n")
        else:
            print(f"    → Modifications detected!")
            print(f"       Changes: {stats['changes']}, "
                  f"Additions: {stats['additions']}, "
                  f"Deletions: {stats['deletions']}")

            # Copy to destination
            copied_file = copy_file_to_destination(current_file, destination_folder)
            print(f"    ✓ Copied to: {copied_file}")

            # This file becomes the new base
            base_file = current_file
            print(f"    → Updated base file to: {base_file.name}\n")

    print("-" * 80)
    print("Processing complete!")


@click.command()
@click.argument('router_name')
@click.argument('source_folder', type=click.Path(exists=True))
@click.argument('destination_folder', type=click.Path())
@click.option('-v', '--verbose', is_flag=True, help='Show detailed statistics for each comparison')
def main(router_name: str, source_folder: str, destination_folder: str, verbose: bool):
    """
    Process router configuration files and copy only those with modifications.

    \b
    Examples:
      python process_router_configs.py router1 /path/to/configs /path/to/output
      python process_router_configs.py router1 /path/to/configs /path/to/output --verbose
    """
    try:
        process_router_configs(
            router_name,
            source_folder,
            destination_folder,
            verbose
        )
    except Exception as e:
        click.echo(f"Error: {str(e)}", err=True)
        sys.exit(1)


if __name__ == '__main__':
    main()
    """
# Basic usage
python process_router_configs.py router1 /path/to/configs /path/to/output

# With verbose mode
python process_router_configs.py router1 /path/to/configs /path/to/output --verbose

# Get help
python process_router_configs.py --help
"""
