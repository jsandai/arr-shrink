import requests
import os
import logging
from typing import List, Dict
import time
import json
import argparse
from datetime import datetime

#############################################################################
# CONFIGURATION - MODIFY THESE SETTINGS                                     #
#############################################################################

# Sonarr connection details
SONARR_URL = 'http://xxx.xxx.xxx.xxx:8989'  # Your Sonarr URL
API_KEY = 'xxxxxx'                          # Your Sonarr API key

# File size threshold - episodes larger than this will be targeted for deletion
MAX_SIZE_GB = 4.0                           # Maximum episode size in GB

# Processing options
BATCH_SIZE = 5                              # Number of files to process in each batch
DELAY_SECONDS = 10                          # Delay between batches in seconds

# Path conversion setting
# Only change this if you see "File does not exist" errors during a dry run.
# Uncomment the line that matches your operating system and comment out the other.

# Windows users: Use double backslashes
MEDIA_PATH_PREFIX = "\\\\PathTo\\Media\\TV Shows\\"  # Example: "C:\\Media\\TV Shows\\" or "\\\\Server\\Media\\TV Shows\\"

# Mac/Linux users: Use forward slashes (uncomment the line below and comment out the Windows line above)
# MEDIA_PATH_PREFIX = "/path/to/media/TV Shows/"  # Example: "/media/TV Shows/" or "/mnt/media/TV Shows/"

#############################################################################
# DO NOT MODIFY BELOW THIS LINE                                            #
#############################################################################

class SonarrShrink:
    def __init__(self, url: str, api_key: str, max_size_gb: float = 2.0):
        self.url = url.rstrip('/')
        self.api_key = api_key
        self.max_size_bytes = max_size_gb * 1024 * 1024 * 1024
        self.headers = {'X-Api-Key': api_key}
        self.processed_ids = set()  # Keep track of processed episode file IDs
        
        # Setup logging (console only)
        logging.basicConfig(
            level=logging.INFO,
            format='%(asctime)s - %(levelname)s - %(message)s'
        )
        self.logger = logging.getLogger(__name__)
        
        # Load previously processed episode IDs if available
        self.history_file = "sonarr-shrink-history.json"
        self.load_history()

    def load_history(self):
        """Load previously processed episode IDs from file"""
        try:
            if os.path.exists(self.history_file):
                with open(self.history_file, 'r') as f:
                    history = json.load(f)
                    
                    # Handle multiple history file formats for backwards compatibility
                    if 'processed_ids' in history:
                        # Old format from original scripts
                        self.processed_ids = set(history.get('processed_ids', []))
                    elif 'processed_episodes' in history:
                        # New format
                        self.processed_ids = set(item['id'] for item in history.get('processed_episodes', []))
                    
                    self.logger.info(f"Loaded {len(self.processed_ids)} previously processed episode IDs")
            else:
                self.processed_ids = set()
        except Exception as e:
            self.logger.error(f"Failed to load history: {str(e)}")
            self.processed_ids = set()

    def save_history(self):
        """Save processed episode IDs to file with additional information"""
        try:
            # Extract episode details for all processed IDs
            processed_details = []
            for episode_id in self.processed_ids:
                # Try to get details from our existing data
                details = {'id': episode_id, 'date_processed': datetime.now().isoformat()}
                
                # Look for this ID in our existing processed files to add more info
                for episode in getattr(self, '_last_batch', []):
                    if episode.get('id') == episode_id:
                        details.update({
                            'series': episode.get('series_title', 'Unknown'),
                            'episode': episode.get('episode_info', 'Unknown'),
                            'size_gb': round(episode.get('size_gb', 0), 2),
                            'path': episode.get('file_path', 'Unknown')
                        })
                        break
                
                processed_details.append(details)
                
            history = {
                'last_run': datetime.now().isoformat(),
                'total_processed': len(self.processed_ids),
                'processed_episodes': processed_details,
                'tool_version': 'sonarr-shrink v1.0'
            }
            
            with open(self.history_file, 'w') as f:
                json.dump(history, f, indent=2)
                
            self.logger.info(f"Saved {len(self.processed_ids)} processed episode IDs to history")
        except Exception as e:
            self.logger.error(f"Failed to save history: {str(e)}")

    def convert_path(self, unix_path: str) -> str:
        """Convert Sonarr's path to an accessible path format"""
        if unix_path.startswith('/media/'):
            path = unix_path[7:]  # Remove '/media/'
        else:
            path = unix_path.lstrip('/')
        
        # Convert to accessible path format
        path = path.replace('/', '\\')
        return f"{MEDIA_PATH_PREFIX}{path}"

    def is_accessible_file(self, file_path: str) -> bool:
        """Check if a file exists and is accessible to this script"""
        try:
            converted_path = self.convert_path(file_path)
            return os.path.exists(converted_path) and os.path.isfile(converted_path)
        except Exception:
            return False

    def test_connection(self) -> bool:
        """Test connection to Sonarr"""
        try:
            response = requests.get(f'{self.url}/api/v3/system/status', headers=self.headers)
            response.raise_for_status()
            self.logger.info("Successfully connected to Sonarr")
            return True
        except Exception as e:
            self.logger.error(f"Failed to connect to Sonarr: {str(e)}")
            return False

    def get_oversized_episodes(self) -> List[Dict]:
        """Get all episodes with files larger than max_size that exist on the filesystem"""
        try:
            # First get all series
            response = requests.get(f'{self.url}/api/v3/series', headers=self.headers)
            response.raise_for_status()
            series_list = response.json()
            
            oversized = []
            skipped_nonexistent = 0
            
            # For each series, get its episodes
            for series in series_list:
                series_id = series['id']
                series_title = series['title']
                
                # Get episodes for this series
                episodes_response = requests.get(f'{self.url}/api/v3/episodefile?seriesId={series_id}', 
                                                headers=self.headers)
                episodes_response.raise_for_status()
                episode_files = episodes_response.json()
                
                # Check each episode file size
                for episode_file in episode_files:
                    # Skip if we've already processed this episode file
                    if episode_file['id'] in self.processed_ids:
                        continue
                        
                    # Skip if the file doesn't exist - don't even show it to the user
                    if not self.is_accessible_file(episode_file['path']):
                        skipped_nonexistent += 1
                        continue
                        
                    size = episode_file.get('size', 0)
                    if size > self.max_size_bytes:
                        # Get episode details to include season/episode info
                        episode_details_response = requests.get(
                            f'{self.url}/api/v3/episode?episodeFileId={episode_file["id"]}',
                            headers=self.headers
                        )
                        episode_details_response.raise_for_status()
                        episode_details = episode_details_response.json()
                        
                        # There may be multiple episodes in the file (multi-episode files)
                        episode_numbers = []
                        season_number = None
                        episode_ids = []
                        for ep in episode_details:
                            if season_number is None:
                                season_number = ep['seasonNumber']
                            episode_numbers.append(ep['episodeNumber'])
                            episode_ids.append(ep['id'])
                        
                        episode_info = f"S{season_number:02d}E{',E'.join([f'{num:02d}' for num in episode_numbers])}"
                        
                        oversized.append({
                            'id': episode_file['id'],
                            'series_id': series_id,
                            'series_title': series_title,
                            'episode_info': episode_info,
                            'file_path': episode_file['path'],
                            'size_gb': size / (1024 * 1024 * 1024),
                            'quality': episode_file.get('quality', {}).get('quality', {}).get('name', 'Unknown'),
                            'episode_ids': episode_ids,
                            'season_number': season_number
                        })
            
            if skipped_nonexistent > 0:
                self.logger.info(f"Skipped {skipped_nonexistent} files that don't exist or can't be accessed")
                
            return oversized
        except Exception as e:
            self.logger.error(f"Failed to get episodes: {str(e)}")
            return []

    def process_episodes(self, dry_run: bool = True, batch_size: int = 5, delay_seconds: int = 10):
        """Process oversized episodes"""
        episodes = self.get_oversized_episodes()
        
        if not episodes:
            self.logger.info("No oversized episodes found that exist on your filesystem")
            return

        self.logger.info(f"Found {len(episodes)} oversized episodes")

        if dry_run:
            self.logger.info("DRY RUN - No files will be deleted")
            for episode in episodes:
                self.logger.info(
                    f"Would delete: {episode['series_title']} - {episode['episode_info']}\n"
                    f"  File: {episode['file_path']}\n"
                    f"  Size: {episode['size_gb']:.2f} GB\n"
                    f"  Quality: {episode['quality']}"
                )
            return

        # Store current batch for history tracking
        self._last_batch = episodes
        
        # Process in batches
        successfully_processed = 0
        for i in range(0, len(episodes), batch_size):
            batch = episodes[i:i + batch_size]
            self.logger.info(f"Processing batch {(i // batch_size) + 1} of {(len(episodes) + batch_size - 1) // batch_size}")
            
            for episode in batch:
                try:
                    # Skip if already processed (double-check)
                    if episode['id'] in self.processed_ids:
                        self.logger.info(f"Skipping already processed episode: {episode['series_title']} - {episode['episode_info']}")
                        continue
                        
                    # Convert path to accessible format
                    converted_path = self.convert_path(episode['file_path'])
                    
                    # One final check before deletion
                    if not os.path.exists(converted_path):
                        self.logger.info(f"Skipping file that no longer exists: {episode['series_title']} - {episode['episode_info']}")
                        self.processed_ids.add(episode['id'])
                        continue
                        
                    current_size = os.path.getsize(converted_path)
                    if current_size < self.max_size_bytes:
                        self.logger.info(f"Skipping file that is now smaller than threshold: {episode['series_title']} - {episode['episode_info']}")
                        continue

                    # Delete the file
                    os.remove(converted_path)
                    self.logger.info(f"Deleted: {episode['series_title']} - {episode['episode_info']} ({episode['size_gb']:.2f} GB)")
                    
                    # Mark as processed
                    self.processed_ids.add(episode['id'])
                    successfully_processed += 1
                    
                    # Save history after each successful deletion
                    if successfully_processed % 10 == 0:
                        self.save_history()

                except Exception as e:
                    self.logger.error(f"Error processing {episode['series_title']} - {episode['episode_info']}: {str(e)}")

            # Delay between batches
            if i + batch_size < len(episodes):
                self.logger.info(f"Waiting {delay_seconds} seconds before next batch...")
                time.sleep(delay_seconds)
                
        # Save history at the end
        self.save_history()
        
        if successfully_processed > 0:
            self.logger.info(f"Successfully deleted {successfully_processed} episode files")
            self.logger.info("NOTE: You should manually refresh your Sonarr library to update its database")
        else:
            self.logger.info("No files were deleted")

def main():
    # Add command-line argument parsing
    parser = argparse.ArgumentParser(description='Sonarr Media Size Manager (sonarr-shrink)')
    parser.add_argument('--execute', action='store_true', 
                        help='Run in execution mode (default is dry run)')
    parser.add_argument('--verify-paths', action='store_true',
                        help='Test if media paths are accessible with current settings')
    args = parser.parse_args()
    
    shrink_tool = SonarrShrink(SONARR_URL, API_KEY, MAX_SIZE_GB)
    
    # Test connection first
    if not shrink_tool.test_connection():
        return
        
    # Path verification mode
    if args.verify_paths:
        print("\nPath Verification Mode")
        print("======================")
        print(f"Testing with MEDIA_PATH_PREFIX: {MEDIA_PATH_PREFIX}")
        
        # Get a sample of episodes to test paths - query the series endpoint first
        response = requests.get(f'{SONARR_URL}/api/v3/series', headers=shrink_tool.headers)
        if response.status_code != 200:
            print("Failed to get series from Sonarr API")
            return
            
        series_list = response.json()
        if not series_list:
            print("No series found in Sonarr")
            return
            
        # Try to get some episode files to test
        sample_files = []
        for series in series_list[:3]:  # Try the first 3 series
            series_id = series['id']
            title = series['title']
            
            ef_response = requests.get(f'{SONARR_URL}/api/v3/episodefile?seriesId={series_id}&pageSize=2', 
                                       headers=shrink_tool.headers)
            if ef_response.status_code == 200:
                episode_files = ef_response.json()
                for ef in episode_files:
                    sample_files.append({
                        'series': title,
                        'path': ef.get('path', 'Unknown')
                    })
                    if len(sample_files) >= 5:
                        break
            
            if len(sample_files) >= 5:
                break
                
        if not sample_files:
            print("No episode files found in Sonarr. This could be due to:")
            print("1. Your Sonarr library is empty")
            print("2. API access issues - check your API key")
            print("3. Sonarr version incompatibility - these scripts are for Sonarr v3+")
            return
            
        print("\nTesting path conversion for sample files:")
        for i, file in enumerate(sample_files, 1):
            sonarr_path = file.get('path', 'Unknown')
            converted_path = shrink_tool.convert_path(sonarr_path)
            exists = os.path.exists(converted_path)
            
            print(f"\nFile {i} ({file.get('series', 'Unknown')}):")
            print(f"  Sonarr path: {sonarr_path}")
            print(f"  Converted path: {converted_path}")
            print(f"  File exists: {'YES' if exists else 'NO'}")
            
        print("\nIf files exist in Sonarr but show as 'NO' above, you need to adjust your MEDIA_PATH_PREFIX setting")
        return
    
    # Get oversized episodes
    episodes = shrink_tool.get_oversized_episodes()
    if not episodes:
        shrink_tool.logger.info("No oversized episodes found that exist on your filesystem")
        shrink_tool.logger.info("If you know these files exist, you may need to check your path conversion settings")
        shrink_tool.logger.info("Try running with --verify-paths to test path conversion")
        return
    
    # Always start with a dry run to show what would be processed
    shrink_tool.process_episodes(dry_run=True, batch_size=BATCH_SIZE, delay_seconds=DELAY_SECONDS)
    
    # Only proceed to deletion if execute mode is enabled
    if not args.execute:
        shrink_tool.logger.info("DRY RUN COMPLETE - Run with --execute to delete files")
        shrink_tool.logger.info("After deletion, you'll need to manually refresh Sonarr's library to update its database")
    else:
        print("\nWARNING: Files will be permanently deleted!")
        response = input("Are you SURE you want to proceed with file deletion? (yes/no): ").lower()
        if response == 'yes':
            shrink_tool.process_episodes(dry_run=False, batch_size=BATCH_SIZE, delay_seconds=DELAY_SECONDS)
        else:
            print("Operation cancelled")

if __name__ == "__main__":
    main()
