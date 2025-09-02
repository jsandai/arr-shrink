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

# Radarr connection details
RADARR_URL = 'http://xxx.xxx.xxx.xxx:7878'  # Your Radarr URL
API_KEY = 'xxxxxx'                          # Your Radarr API key

# File size threshold - movies larger than this will be targeted for deletion
MAX_SIZE_GB = 10.0                          # Maximum movie size in GB

# Processing options
BATCH_SIZE = 5                              # Number of files to process in each batch
DELAY_SECONDS = 10                          # Delay between batches in seconds

# Path conversion setting
# Only change this if you see "File does not exist" errors during a dry run.
# Uncomment the line that matches your operating system and comment out the other.

# Windows users: Use double backslashes
MEDIA_PATH_PREFIX = "\\\\PathTo\\Media\\Movies\\"  # Example: "C:\\Media\\Movies\\" or "\\\\Server\\Media\\Movies\\"

# Mac/Linux users: Use forward slashes (uncomment the line below and comment out the Windows line above)
# MEDIA_PATH_PREFIX = "/path/to/media/Movies/"  # Example: "/media/Movies/" or "/mnt/media/Movies/"

#############################################################################
# DO NOT MODIFY BELOW THIS LINE                                            #
#############################################################################

class RadarrShrink:
    def __init__(self, url: str, api_key: str, max_size_gb: float = 10.0):
        self.url = url.rstrip('/')
        self.api_key = api_key
        self.max_size_bytes = max_size_gb * 1024 * 1024 * 1024
        self.headers = {'X-Api-Key': api_key}
        self.processed_ids = set()  # Keep track of processed movie file IDs
        
        # Setup logging (console only)
        logging.basicConfig(
            level=logging.INFO,
            format='%(asctime)s - %(levelname)s - %(message)s'
        )
        self.logger = logging.getLogger(__name__)
        
        # Load previously processed movie IDs if available
        self.history_file = "radarr-shrink-history.json"
        self.load_history()

    def load_history(self):
        """Load previously processed movie IDs from file"""
        try:
            if os.path.exists(self.history_file):
                with open(self.history_file, 'r') as f:
                    history = json.load(f)
                    
                    # Handle multiple history file formats for backwards compatibility
                    if 'processed_ids' in history:
                        # Old format from original scripts
                        self.processed_ids = set(history.get('processed_ids', []))
                    elif 'processed_movies' in history:
                        # New format
                        self.processed_ids = set(item['id'] for item in history.get('processed_movies', []))
                    
                    self.logger.info(f"Loaded {len(self.processed_ids)} previously processed movie IDs")
            else:
                self.processed_ids = set()
        except Exception as e:
            self.logger.error(f"Failed to load history: {str(e)}")
            self.processed_ids = set()

    def save_history(self):
        """Save processed movie IDs to file with additional information"""
        try:
            # Extract movie details for all processed IDs
            processed_details = []
            for movie_file_id in self.processed_ids:
                # Try to get details from our existing data
                details = {'id': movie_file_id, 'date_processed': datetime.now().isoformat()}
                
                # Look for this ID in our existing processed files to add more info
                for movie in getattr(self, '_last_batch', []):
                    if movie.get('movie_file_id') == movie_file_id:
                        details.update({
                            'title': movie.get('title', 'Unknown'),
                            'size_gb': round(movie.get('size_gb', 0), 2),
                            'path': movie.get('file_path', 'Unknown')
                        })
                        break
                
                processed_details.append(details)
                
            history = {
                'last_run': datetime.now().isoformat(),
                'total_processed': len(self.processed_ids),
                'processed_movies': processed_details,
                'tool_version': 'radarr-shrink v1.0'
            }
            
            with open(self.history_file, 'w') as f:
                json.dump(history, f, indent=2)
                
            self.logger.info(f"Saved {len(self.processed_ids)} processed movie IDs to history")
        except Exception as e:
            self.logger.error(f"Failed to save history: {str(e)}")

    def convert_path(self, unix_path: str) -> str:
        """Convert Radarr's path to an accessible path format"""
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
        """Test connection to Radarr"""
        try:
            response = requests.get(f'{self.url}/api/v3/system/status', headers=self.headers)
            response.raise_for_status()
            self.logger.info("Successfully connected to Radarr")
            return True
        except Exception as e:
            self.logger.error(f"Failed to connect to Radarr: {str(e)}")
            return False

    def get_oversized_movies(self) -> List[Dict]:
        """Get all movies with files larger than max_size that exist on the filesystem"""
        try:
            response = requests.get(f'{self.url}/api/v3/movie', headers=self.headers)
            response.raise_for_status()
            movies = response.json()
            
            oversized = []
            skipped_nonexistent = 0
            
            for movie in movies:
                if not movie.get('movieFile'):
                    continue
                
                # Skip if we've already processed this movie file
                movie_file_id = movie['movieFile']['id']
                if movie_file_id in self.processed_ids:
                    continue
                    
                # Skip if the file doesn't exist - don't even show it to the user
                if not self.is_accessible_file(movie['movieFile']['path']):
                    skipped_nonexistent += 1
                    continue
                    
                size = movie['movieFile'].get('size', 0)
                if size > self.max_size_bytes:
                    oversized.append({
                        'id': movie['id'],
                        'title': movie['title'],
                        'file_path': movie['movieFile']['path'],
                        'size_gb': size / (1024 * 1024 * 1024),
                        'quality': movie['movieFile'].get('quality', {}).get('quality', {}).get('name', 'Unknown'),
                        'movie_file_id': movie_file_id
                    })
            
            if skipped_nonexistent > 0:
                self.logger.info(f"Skipped {skipped_nonexistent} files that don't exist or can't be accessed")
                
            return oversized
        except Exception as e:
            self.logger.error(f"Failed to get movies: {str(e)}")
            return []

    def process_movies(self, dry_run: bool = True, batch_size: int = 5, delay_seconds: int = 10):
        """Process oversized movies"""
        movies = self.get_oversized_movies()
        
        if not movies:
            self.logger.info("No oversized movies found that exist on your filesystem")
            return

        self.logger.info(f"Found {len(movies)} oversized movies")

        if dry_run:
            self.logger.info("DRY RUN - No files will be deleted")
            for movie in movies:
                self.logger.info(
                    f"Would delete: {movie['title']}\n"
                    f"  File: {movie['file_path']}\n"
                    f"  Size: {movie['size_gb']:.2f} GB\n"
                    f"  Quality: {movie['quality']}"
                )
            return

        # Store current batch for history tracking
        self._last_batch = movies
        
        # Process in batches
        successfully_processed = 0
        for i in range(0, len(movies), batch_size):
            batch = movies[i:i + batch_size]
            self.logger.info(f"Processing batch {(i // batch_size) + 1} of {(len(movies) + batch_size - 1) // batch_size}")
            
            for movie in batch:
                try:
                    # Skip if already processed (double-check)
                    if movie['movie_file_id'] in self.processed_ids:
                        self.logger.info(f"Skipping already processed movie: {movie['title']}")
                        continue
                        
                    # Convert path to accessible format
                    converted_path = self.convert_path(movie['file_path'])
                    
                    # One final check before deletion
                    if not os.path.exists(converted_path):
                        self.logger.info(f"Skipping file that no longer exists: {movie['title']}")
                        self.processed_ids.add(movie['movie_file_id'])
                        continue
                        
                    current_size = os.path.getsize(converted_path)
                    if current_size < self.max_size_bytes:
                        self.logger.info(f"Skipping file that is now smaller than threshold: {movie['title']}")
                        continue

                    # Delete the file
                    os.remove(converted_path)
                    self.logger.info(f"Deleted: {movie['title']} ({movie['size_gb']:.2f} GB)")
                    
                    # Mark as processed
                    self.processed_ids.add(movie['movie_file_id'])
                    successfully_processed += 1
                    
                    # Save history after each successful deletion
                    if successfully_processed % 10 == 0:
                        self.save_history()

                except Exception as e:
                    self.logger.error(f"Error processing {movie['title']}: {str(e)}")

            # Delay between batches
            if i + batch_size < len(movies):
                self.logger.info(f"Waiting {delay_seconds} seconds before next batch...")
                time.sleep(delay_seconds)
                
        # Save history at the end
        self.save_history()
        
        if successfully_processed > 0:
            self.logger.info(f"Successfully deleted {successfully_processed} movie files")
            self.logger.info("NOTE: You should manually refresh your Radarr library to update its database")
        else:
            self.logger.info("No files were deleted")

def main():
    # Add command-line argument parsing
    parser = argparse.ArgumentParser(description='Radarr Media Size Manager (radarr-shrink)')
    parser.add_argument('--execute', action='store_true', 
                        help='Run in execution mode (default is dry run)')
    parser.add_argument('--verify-paths', action='store_true',
                        help='Test if media paths are accessible with current settings')
    args = parser.parse_args()
    
    shrink_tool = RadarrShrink(RADARR_URL, API_KEY, MAX_SIZE_GB)
    
    # Test connection first
    if not shrink_tool.test_connection():
        return
        
    # Path verification mode
    if args.verify_paths:
        print("\nPath Verification Mode")
        print("======================")
        print(f"Testing with MEDIA_PATH_PREFIX: {MEDIA_PATH_PREFIX}")
        
        # Get a sample of movies to test paths
        response = requests.get(f'{RADARR_URL}/api/v3/movie?pageSize=5', headers=shrink_tool.headers)
        if response.status_code != 200:
            print("Failed to get movies from Radarr API")
            return
            
        movies_list = response.json()
        if not movies_list:
            print("No movies found in Radarr")
            return
            
        # Try to get movie files to test
        sample_files = []
        for movie in movies_list[:5]:
            if movie.get('movieFile'):
                sample_files.append({
                    'title': movie['title'],
                    'path': movie['movieFile'].get('path', 'Unknown')
                })
                
        if not sample_files:
            print("No movie files found in Radarr. This could be due to:")
            print("1. Your Radarr library has no downloaded movies")
            print("2. API access issues - check your API key")
            print("3. Radarr version incompatibility - these scripts are for Radarr v3+")
            return
            
        print("\nTesting path conversion for sample files:")
        for i, file in enumerate(sample_files, 1):
            radarr_path = file.get('path', 'Unknown')
            converted_path = shrink_tool.convert_path(radarr_path)
            exists = os.path.exists(converted_path)
            
            print(f"\nFile {i} ({file.get('title', 'Unknown')}):")
            print(f"  Radarr path: {radarr_path}")
            print(f"  Converted path: {converted_path}")
            print(f"  File exists: {'YES' if exists else 'NO'}")
            
        print("\nIf files exist in Radarr but show as 'NO' above, you need to adjust your MEDIA_PATH_PREFIX setting")
        return
    
    # Get oversized movies
    movies = shrink_tool.get_oversized_movies()
    if not movies:
        shrink_tool.logger.info("No oversized movies found that exist on your filesystem")
        shrink_tool.logger.info("If you know these files exist, you may need to check your path conversion settings")
        shrink_tool.logger.info("Try running with --verify-paths to test path conversion")
        return
    
    # Always start with a dry run to show what would be processed
    shrink_tool.process_movies(dry_run=True, batch_size=BATCH_SIZE, delay_seconds=DELAY_SECONDS)
    
    # Only proceed to deletion if execute mode is enabled
    if not args.execute:
        shrink_tool.logger.info("DRY RUN COMPLETE - Run with --execute to delete files")
        shrink_tool.logger.info("After deletion, you'll need to manually refresh your Radarr library to update its database")
    else:
        print("\nWARNING: Files will be permanently deleted!")
        response = input("Are you SURE you want to proceed with file deletion? (yes/no): ").lower()
        if response == 'yes':
            shrink_tool.process_movies(dry_run=False, batch_size=BATCH_SIZE, delay_seconds=DELAY_SECONDS)
        else:
            print("Operation cancelled")

if __name__ == "__main__":
    main()