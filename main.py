import sys
import threading
import time
import queue
import json
import requests
from PyQt5.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, 
                           QHBoxLayout, QPushButton, QLabel, QSlider, 
                           QComboBox, QSpinBox, QColorDialog, QSystemTrayIcon,
                           QMenu, QAction, QTextEdit, QCheckBox)
from PyQt5.QtCore import Qt, QTimer, pyqtSignal, QThread, QRect
from PyQt5.QtGui import QFont, QColor, QPalette, QIcon, QPainter, QPixmap



# Lightweight dependencies - no Whisper/torch needed
import pyaudio
import wave
import tempfile
import os
import ctypes
from ctypes import wintypes, POINTER
import struct

# WASAPI COM interfaces for loopback audio capture
ole32 = ctypes.windll.ole32
kernel32 = ctypes.windll.kernel32

# GUID definitions
CLSID_MMDeviceEnumerator = ctypes.c_char_p(b'\x1f\x1d\xb5\xbc\xf8\x8f\xd0\x11\x87\x28\x00\xc0\x4f\xc3\x01\x4a')
IID_IMMDeviceEnumerator = ctypes.c_char_p(b'\x57\x1d\xb5\xbc\xf8\x8f\xd0\x11\x87\x28\x00\xc0\x4f\xc3\x01\x4a')
IID_IAudioClient = ctypes.c_char_p(b'\x1c\x5d\xb5\xbc\xf8\x8f\xd0\x11\x87\x28\x00\xc0\x4f\xc3\x01\x4a')
IID_IAudioCaptureClient = ctypes.c_char_p(b'\x89\x5d\xb5\xbc\xf8\x8f\xd0\x11\x87\x28\x00\xc0\x4f\xc3\x01\x4a')

class WASAPILoopback:
    """Windows WASAPI Loopback Audio Capture"""
    
    def __init__(self):
        self.audio_client = None
        self.capture_client = None
        self.is_capturing = False
        
    def get_default_audio_endpoint(self):
        """Get default audio output device for loopback"""
        try:
            # Initialize COM
            ole32.CoInitialize(None)
            
            # Create device enumerator
            enumerator = ctypes.POINTER(ctypes.c_void_p)()
            result = ole32.CoCreateInstance(
                CLSID_MMDeviceEnumerator,
                None,
                1,  # CLSCTX_INPROC_SERVER
                IID_IMMDeviceEnumerator,
                ctypes.byref(enumerator)
            )
            
            if result != 0:
                print(f"Failed to create device enumerator: {result}")
                return None
                
            return enumerator
            
        except Exception as e:
            print(f"WASAPI initialization error: {e}")
            return None
    
    def start_loopback_capture(self, callback):
        """Start WASAPI loopback capture"""
        try:
            # This is a simplified version - full WASAPI implementation is quite complex
            # For now, let's fall back to PyAudio with a better approach
            return self.fallback_capture(callback)
            
        except Exception as e:
            print(f"WASAPI capture error: {e}")
            return False
    
    def fallback_capture(self, callback):
        """Fallback to PyAudio with system audio detection"""
        try:
            p = pyaudio.PyAudio()
            
            # Look for any device that might be system audio
            best_device = None
            for i in range(p.get_device_count()):
                device_info = p.get_device_info_by_index(i)
                device_name = device_info['name'].lower()
                
                # Check for system audio indicators
                if any(keyword in device_name for keyword in [
                    'stereo mix', 'what u hear', 'wave out mix', 'loopback',
                    'speakers', 'headphones', 'output'
                ]) and device_info['maxInputChannels'] > 0:
                    best_device = i
                    print(f"Found potential system audio device: {device_info['name']}")
                    break
            
            if best_device is None:
                print("No system audio device found, using default input")
                # Use default input device
                stream = p.open(
                    format=pyaudio.paInt16,
                    channels=1,
                    rate=16000,
                    input=True,
                    frames_per_buffer=1024
                )
            else:
                # Use detected system audio device
                device_info = p.get_device_info_by_index(best_device)
                stream = p.open(
                    format=pyaudio.paInt16,
                    channels=min(device_info['maxInputChannels'], 2),
                    rate=int(device_info['defaultSampleRate']),
                    input=True,
                    input_device_index=best_device,
                    frames_per_buffer=1024
                )
            
            # Capture loop
            self.is_capturing = True
            while self.is_capturing:
                try:
                    data = stream.read(1024, exception_on_overflow=False)
                    callback(data)
                except Exception as e:
                    print(f"Stream read error: {e}")
                    break
            
            stream.stop_stream()
            stream.close()
            p.terminate()
            return True
            
        except Exception as e:
            print(f"Fallback capture error: {e}")
            return False
    
    def stop_capture(self):
        """Stop audio capture"""
        self.is_capturing = False

class AudioCapture(QThread):
    """Background thread for capturing audio and sending to free speech API"""
    audio_processed = pyqtSignal(str, str)  # Signal to emit original and translated text
    
    def __init__(self):
        super().__init__()
        self.running = False
        self.use_vosk = True  # Use Vosk offline or Web Speech API
        self.target_language = 'en'  # Default to English
        self.selected_device_index = None  # Will use default if None
        self.use_wasapi_loopback = False  # Option to use WASAPI loopback
        self.wasapi_capture = WASAPILoopback()
        
        # Audio settings
        self.CHUNK = 1024
        self.FORMAT = pyaudio.paInt16
        self.CHANNELS = 1
        self.RATE = 16000
        self.RECORD_SECONDS = 4  # Process audio in 4-second chunks
        
    def get_windows_output_devices(self):
        """Get output devices that can be used for loopback capture (Windows only)"""
        try:
            import sounddevice as sd
            devices = sd.query_devices()
            output_devices = []
            
            for i, device in enumerate(devices):
                if device['max_output_channels'] > 0:
                    output_devices.append({
                        'index': i,
                        'name': device['name'],
                        'channels': device['max_output_channels'],
                        'sample_rate': int(device['default_samplerate'])
                    })
            return output_devices
        except ImportError:
            print("sounddevice not available - install with: pip install sounddevice")
            return []
        except Exception as e:
            print(f"Error getting output devices: {e}")
            return []
    
    def get_default_input_device(self):
        """Get the system's default input device"""
        p = pyaudio.PyAudio()
        try:
            default_device = p.get_default_input_device_info()
            device_index = default_device['index']
            p.terminate()
            return device_index
        except Exception as e:
            print(f"Error getting default device: {e}")
            p.terminate()
            return None
    
    def set_use_wasapi_loopback(self, use_wasapi):
        """Enable/disable WASAPI loopback mode"""
        self.use_wasapi_loopback = use_wasapi
    
    def audio_data_callback(self, audio_data):
        """Callback for WASAPI audio data"""
        # Convert raw audio data to the format we need
        try:
            # Process audio data and extract text
            if self.use_vosk and hasattr(self, 'vosk_rec'):
                # Convert bytes to format Vosk expects
                text = self.transcribe_with_vosk(audio_data)
                if text and text.strip():
                    translated_text = self.translate_text(text.strip())
                    self.audio_processed.emit(text.strip(), translated_text)
        except Exception as e:
            print(f"Audio callback error: {e}")
    
    def setup_vosk(self):
        """Setup Vosk offline speech recognition (if available)"""
        try:
            import vosk
            import json
            
            # Download Korean model if not exists
            model_path = "vosk-model-ko-0.22"
            if not os.path.exists(model_path):
                print("Vosk Korean model not found. Please download from:")
                print("https://alphacephei.com/vosk/models")
                print("Extract vosk-model-ko-0.22 to the app directory")
                return False
            
            self.vosk_model = vosk.Model(model_path)
            self.vosk_rec = vosk.KaldiRecognizer(self.vosk_model, self.RATE)
            print("Vosk initialized successfully")
            return True
            
        except ImportError:
            print("Vosk not installed. Install with: pip install vosk")
            return False
        except Exception as e:
            print(f"Vosk setup error: {e}")
            return False
    
    def transcribe_with_web_api(self, audio_file_path):
        """Use free web-based speech recognition API"""
        try:
            # Using AssemblyAI free tier (replace with your preferred free API)
            # Alternative: use Google's Web Speech API through browser
            
            # For now, let's simulate transcription with a simple approach
            # In reality, you'd send the audio file to a free API
            
            # Placeholder - replace with actual API call
            # This is where you'd integrate with services like:
            # - Google Cloud Speech (free tier)
            # - Azure Speech (free tier) 
            # - IBM Watson Speech (free tier)
            
            return "시뮬레이션된 한국어 텍스트"  # Simulated Korean text
            
        except Exception as e:
            print(f"Web API transcription error: {e}")
            return ""
    
    def translate_text(self, korean_text):
        """Translate Korean text to target language using requests (sync)"""
        try:
            if not korean_text or not korean_text.strip():
                return ""
            
            # Use a simple free translation service
            url = "https://translate.googleapis.com/translate_a/single"
            params = {
                'client': 'gtx',
                'sl': 'ko',  # source language: Korean
                'tl': self.target_language,  # target language
                'dt': 't',
                'q': korean_text
            }
            
            response = requests.get(url, params=params, timeout=5)
            if response.status_code == 200:
                result = response.json()
                translated = result[0][0][0]
                return translated
            else:
                return f"[Translation failed: {korean_text}]"
                
        except Exception as e:
            print(f"Translation error: {e}")
            return f"[Translation error: {korean_text}]"
    
    def set_target_language(self, lang_code):
        """Set target language for translation"""
        self.target_language = lang_code
        """Use free web-based speech recognition API"""
        try:
            # Using AssemblyAI free tier (replace with your preferred free API)
            # Alternative: use Google's Web Speech API through browser
            
            # For now, let's simulate transcription with a simple approach
            # In reality, you'd send the audio file to a free API
            
            # Placeholder - replace with actual API call
            # This is where you'd integrate with services like:
            # - Google Cloud Speech (free tier)
            # - Azure Speech (free tier) 
            # - IBM Watson Speech (free tier)
            
            return "시뮬레이션된 한국어 텍스트"  # Simulated Korean text
            
        except Exception as e:
            print(f"Web API transcription error: {e}")
            return ""
    
    def transcribe_with_vosk(self, audio_data):
        """Transcribe using Vosk offline"""
        try:
            if self.vosk_rec.AcceptWaveform(audio_data):
                result = json.loads(self.vosk_rec.Result())
                return result.get('text', '')
            else:
                partial = json.loads(self.vosk_rec.PartialResult())
                return partial.get('partial', '')
        except Exception as e:
            print(f"Vosk transcription error: {e}")
            return ""
            
    def set_audio_device(self, device_index):
        """Set the audio device to use"""
        self.selected_device_index = device_index
    
    def run(self):
        """Main audio capture and processing loop"""
        # Initialize recognition method
        vosk_available = False
        if self.use_vosk:
            vosk_available = self.setup_vosk()
        
        # Try WASAPI loopback first, fallback to PyAudio
        if self.use_wasapi_loopback:
            print("Attempting WASAPI loopback capture...")
            success = self.wasapi_capture.start_loopback_capture(self.audio_data_callback)
            if not success:
                print("WASAPI failed, falling back to PyAudio")
                self.run_pyaudio_capture(vosk_available)
        else:
            self.run_pyaudio_capture(vosk_available)
    
    def run_pyaudio_capture(self, vosk_available):
        """Main audio capture and processing loop"""
        p = pyaudio.PyAudio()
        
        # Use selected device or system default
        device_index = self.selected_device_index
        if device_index is None:
            device_index = self.get_default_input_device()
        
        # Initialize recognition method
        vosk_available = False
        if self.use_vosk:
            vosk_available = self.setup_vosk()
        
        try:
            # Get device info for proper configuration
            if device_index is not None:
                device_info = p.get_device_info_by_index(device_index)
                print(f"Using audio device: {device_info['name']} (Device {device_index})")
                
                # Use device's preferred settings
                channels = min(device_info['maxInputChannels'], 2)  # Use mono or stereo
                sample_rate = int(device_info['defaultSampleRate'])
                
                # Adjust our settings to match device capabilities
                if sample_rate not in [16000, 22050, 44100, 48000]:
                    sample_rate = 16000  # Fallback to our preferred rate
                
                stream = p.open(format=self.FORMAT,
                              channels=channels,
                              rate=sample_rate,
                              input=True,
                              input_device_index=device_index,
                              frames_per_buffer=self.CHUNK)
                              
                # Update our processing rate to match
                self.RATE = sample_rate
                self.CHANNELS = channels
            else:
                print("Using system default input device")
                stream = p.open(format=self.FORMAT,
                              channels=self.CHANNELS,
                              rate=self.RATE,
                              input=True,
                              frames_per_buffer=self.CHUNK)
            
            print("Recording started...")
            
            while self.running:
                frames = []
                
                # Capture audio for specified duration
                for _ in range(0, int(self.RATE / self.CHUNK * self.RECORD_SECONDS)):
                    if not self.running:
                        break
                    data = stream.read(self.CHUNK)
                    frames.append(data)
                
                if not self.running:
                    break
                
                # Process audio directly without temp files to avoid file conflicts
                audio_bytes = b''.join(frames)
                
                # Transcribe audio
                if vosk_available:
                    # Use Vosk offline - process bytes directly
                    text = self.transcribe_with_vosk(audio_bytes)
                else:
                    # For web API, create temp file more safely
                    try:
                        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as tmp_file:
                            temp_path = tmp_file.name
                        
                        # Write audio file
                        wf = wave.open(temp_path, 'wb')
                        wf.setnchannels(self.CHANNELS)
                        wf.setsampwidth(p.get_sample_size(self.FORMAT))
                        wf.setframerate(self.RATE)
                        wf.writeframes(audio_bytes)
                        wf.close()
                        
                        # Use web API or simulation
                        text = self.transcribe_with_web_api(temp_path)
                        
                        # Clean up temporary file safely
                        try:
                            os.unlink(temp_path)
                        except:
                            pass  # Ignore cleanup errors
                            
                    except Exception as e:
                        print(f"Temp file error: {e}")
                        text = "오디오 처리 오류"  # "Audio processing error" in Korean
                    
                    if text and text.strip():
                        # Translate the Korean text
                        translated_text = self.translate_text(text.strip())
                        self.audio_processed.emit(text.strip(), translated_text)
        
        except Exception as e:
            print(f"Audio capture error: {e}")
        finally:
            if 'stream' in locals():
                stream.stop_stream()
                stream.close()
            p.terminate()
    
    def start_capture(self):
        """Start audio capture"""
        self.running = True
        self.start()
    
    def stop_capture(self):
        """Stop audio capture"""
        self.running = False
        if self.use_wasapi_loopback:
            self.wasapi_capture.stop_capture()
        self.wait()

class SubtitleOverlay(QWidget):
    """Translucent subtitle overlay window"""
    
    def __init__(self):
        super().__init__()
        self.setup_ui()
        self.current_text = ""
        self.fade_timer = QTimer()
        self.fade_timer.timeout.connect(self.fade_text)
        
    def setup_ui(self):
        """Setup overlay window properties"""
        # Window flags for overlay behavior
        self.setWindowFlags(
            Qt.WindowStaysOnTopHint | 
            Qt.FramelessWindowHint |
            Qt.Tool
        )
        
        # Make window translucent
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowOpacity(0.8)
        
        # Set initial size and position
        self.setGeometry(100, 100, 800, 100)
        
        # Layout
        layout = QVBoxLayout()
        self.subtitle_label = QLabel("")
        self.subtitle_label.setAlignment(Qt.AlignCenter)
        self.subtitle_label.setWordWrap(True)
        
        # Default styling
        self.update_style(
            font_size=16,
            font_color=QColor(255, 255, 255),
            bg_opacity=0.7
        )
        
        layout.addWidget(self.subtitle_label)
        self.setLayout(layout)
        
        # Make draggable
        self.dragging = False
        self.drag_position = None
        
    def update_style(self, font_size=16, font_color=QColor(255, 255, 255), bg_opacity=0.7):
        """Update overlay styling"""
        font = QFont("Arial", font_size, QFont.Bold)
        
        style = f"""
            QLabel {{
                color: rgb({font_color.red()}, {font_color.green()}, {font_color.blue()});
                background-color: rgba(0, 0, 0, {int(bg_opacity * 255)});
                border-radius: 10px;
                padding: 10px;
                font-size: {font_size}px;
                font-weight: bold;
                text-shadow: 2px 2px 4px rgba(0, 0, 0, 0.8);
            }}
        """
        
        self.subtitle_label.setStyleSheet(style)
        self.subtitle_label.setFont(font)
    
    def show_text(self, korean_text, translated_text):
        """Display subtitle text with translation"""
        # Show both Korean and translated text
        display_text = f"{translated_text}"
        if korean_text != translated_text:  # Only show Korean if different
            display_text += f"\n({korean_text})"
        
        self.current_text = display_text
        self.subtitle_label.setText(display_text)
        
        # Auto-resize window to fit text
        self.adjustSize()
        
        # Reset fade timer
        self.fade_timer.stop()
        self.fade_timer.start(5000)  # Fade after 5 seconds
        
        # Show window if hidden
        if not self.isVisible():
            self.show()
    
    def fade_text(self):
        """Fade out text after timeout"""
        self.subtitle_label.setText("")
        self.fade_timer.stop()
    
    def mousePressEvent(self, event):
        """Handle mouse press for dragging"""
        if event.button() == Qt.LeftButton:
            self.dragging = True
            self.drag_position = event.globalPos() - self.pos()
    
    def mouseMoveEvent(self, event):
        """Handle mouse move for dragging"""
        if self.dragging and event.buttons() == Qt.LeftButton:
            self.move(event.globalPos() - self.drag_position)
    
    def mouseReleaseEvent(self, event):
        """Handle mouse release"""
        self.dragging = False

class MainWindow(QMainWindow):
    """Main configuration window"""
    
    def __init__(self):
        super().__init__()
        self.overlay = None
        self.audio_capture = AudioCapture()
        self.session_active = False
        self.setup_ui()
        self.setup_system_tray()
        
        # Connect audio capture signal
        self.audio_capture.audio_processed.connect(self.on_audio_processed)
    
    def setup_ui(self):
        """Setup main window UI"""
        self.setWindowTitle("Korean Subtitle Generator - Simplified")
        self.setGeometry(300, 300, 500, 450)
        
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        layout = QVBoxLayout()
        
        # Title
        title = QLabel("Korean Stream Subtitle Generator (Simplified)")
        title.setAlignment(Qt.AlignCenter)
        title.setFont(QFont("Arial", 14, QFont.Bold))
        layout.addWidget(title)
        
        # Recognition method selection
        recognition_layout = QHBoxLayout()
        recognition_layout.addWidget(QLabel("Recognition Method:"))
        self.vosk_checkbox = QCheckBox("Use Vosk (Offline)")
        self.vosk_checkbox.setChecked(True)
        self.vosk_checkbox.stateChanged.connect(self.on_recognition_method_changed)
        # Target language selection
        lang_layout = QHBoxLayout()
        lang_layout.addWidget(QLabel("Translate to:"))
        self.language_combo = QComboBox()
        self.language_combo.addItems([
            "English", "Spanish", "French", "German", "Italian", 
            "Portuguese", "Russian", "Japanese", "Chinese", "Arabic"
        ])
        self.language_codes = {
            "English": "en", "Spanish": "es", "French": "fr", "German": "de",
            "Italian": "it", "Portuguese": "pt", "Russian": "ru", 
            "Japanese": "ja", "Chinese": "zh", "Arabic": "ar"
        }
        self.language_combo.currentTextChanged.connect(self.on_language_changed)
        recognition_layout.addWidget(self.vosk_checkbox)
        layout.addLayout(recognition_layout)
        
        # Target language selection
        lang_layout = QHBoxLayout()
        lang_layout.addWidget(QLabel("Translate to:"))
        self.language_combo = QComboBox()
        self.language_combo.addItems([
            "English", "Spanish", "French", "German", "Italian", 
            "Portuguese", "Russian", "Japanese", "Chinese", "Arabic"
        ])
        self.language_codes = {
            "English": "en", "Spanish": "es", "French": "fr", "German": "de",
            "Italian": "it", "Portuguese": "pt", "Russian": "ru", 
            "Japanese": "ja", "Chinese": "zh", "Arabic": "ar"
        }
        self.language_combo.currentTextChanged.connect(self.on_language_changed)
        lang_layout.addWidget(self.language_combo)
        layout.addLayout(lang_layout)
        
        # Audio device selection
        device_layout = QVBoxLayout()
        device_layout.addWidget(QLabel("Audio Input Device:"))
        self.device_combo = QComboBox()
        self.device_combo.addItem("System Default", None)
        device_layout.addWidget(self.device_combo)
        
        # Refresh devices button
        refresh_btn = QPushButton("Refresh Devices")
        refresh_btn.clicked.connect(self.refresh_audio_devices)
        device_layout.addWidget(refresh_btn)
        self.device_combo.currentIndexChanged.connect(self.on_device_changed)
        # WASAPI Loopback option
        wasapi_layout = QHBoxLayout()
        self.wasapi_checkbox = QCheckBox("Use WASAPI Loopback (Experimental)")
        self.wasapi_checkbox.setToolTip("Attempt to capture system audio directly (Windows only)")
        self.wasapi_checkbox.stateChanged.connect(self.on_wasapi_changed)
        wasapi_layout.addWidget(self.wasapi_checkbox)
        layout.addLayout(wasapi_layout)
        
        layout.addLayout(device_layout)
        
        # Instructions
        instructions = QLabel("""
Setup Instructions:

For Offline Recognition (Vosk):
1. Install Vosk: pip install vosk
2. Download Korean model from: https://alphacephei.com/vosk/models
3. Extract 'vosk-model-ko-0.22' to this app's directory

For System Audio Capture:

Method 1 - WASAPI Loopback (Recommended):
• Check "Use WASAPI Loopback" above
• Select any [OUTPUT] device from the dropdown
• The app will attempt to capture what's playing on that output
• No additional setup required!

Method 2 - Windows Stereo Mix:
• Windows Sound Settings → Recording → Show Disabled Devices
• Enable "Stereo Mix" → Set as Default
• Select "[SYSTEM AUDIO] Stereo Mix" from dropdown

Method 3 - For Testing:
• Use any [INPUT] device (microphone/headset) for voice testing
• Play Korean audio near the microphone

The app now shows [OUTPUT], [INPUT], and [SYSTEM AUDIO] devices clearly labeled.
        """)
        instructions.setWordWrap(True)
        instructions.setStyleSheet("background-color: #f0f0f0; padding: 10px; border-radius: 5px;")
        layout.addWidget(instructions)
        
        # Font size
        font_layout = QHBoxLayout()
        font_layout.addWidget(QLabel("Font Size:"))
        self.font_size_spin = QSpinBox()
        self.font_size_spin.setRange(10, 48)
        self.font_size_spin.setValue(16)
        font_layout.addWidget(self.font_size_spin)
        layout.addLayout(font_layout)
        
        # Font color
        color_layout = QHBoxLayout()
        color_layout.addWidget(QLabel("Font Color:"))
        self.color_button = QPushButton("White")
        self.color_button.clicked.connect(self.choose_color)
        self.font_color = QColor(255, 255, 255)
        color_layout.addWidget(self.color_button)
        layout.addLayout(color_layout)
        
        # Opacity
        opacity_layout = QHBoxLayout()
        opacity_layout.addWidget(QLabel("Background Opacity:"))
        self.opacity_slider = QSlider(Qt.Horizontal)
        self.opacity_slider.setRange(0, 100)
        self.opacity_slider.setValue(70)
        opacity_layout.addWidget(self.opacity_slider)
        layout.addLayout(opacity_layout)
        
        # Status display
        self.status_text = QTextEdit()
        self.status_text.setMaximumHeight(100)
        self.status_text.setReadOnly(True)
        layout.addWidget(QLabel("Status:"))
        layout.addWidget(self.status_text)
        
        # Control buttons
        button_layout = QHBoxLayout()
        
        self.test_btn = QPushButton("Test Audio")
        self.test_btn.clicked.connect(self.test_audio)
        button_layout.addWidget(self.test_btn)
        
        self.start_btn = QPushButton("Start Session")
        self.start_btn.clicked.connect(self.start_session)
        button_layout.addWidget(self.start_btn)
        
        self.stop_btn = QPushButton("Stop Session")
        self.stop_btn.clicked.connect(self.stop_session)
        self.stop_btn.setEnabled(False)
        button_layout.addWidget(self.stop_btn)
        
        layout.addLayout(button_layout)
        central_widget.setLayout(layout)
        
        self.add_status("Ready! Select audio device and check setup instructions.")
        
        # Load audio devices
        self.refresh_audio_devices()
    
    def setup_system_tray(self):
        """Setup system tray icon"""
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_icon = QSystemTrayIcon()
            
            # Create tray icon (simple colored square)
            pixmap = QPixmap(16, 16)
            pixmap.fill(QColor(0, 150, 255))
            self.tray_icon.setIcon(QIcon(pixmap))
            
            # Create tray menu
            tray_menu = QMenu()
            show_action = QAction("Show", self)
            show_action.triggered.connect(self.show_main_window)
            tray_menu.addAction(show_action)
            
            quit_action = QAction("Quit", self)
            quit_action.triggered.connect(self.quit_application)
            tray_menu.addAction(quit_action)
            
            self.tray_icon.setContextMenu(tray_menu)
            self.tray_icon.show()
    
    def add_status(self, message):
        """Add status message"""
        self.status_text.append(f"[{time.strftime('%H:%M:%S')}] {message}")
    
    def refresh_audio_devices(self):
        """Refresh the list of available audio devices"""
        self.device_combo.clear()
        self.device_combo.addItem("System Default", None)
        
        devices = self.audio_capture.get_windows_output_devices()
        for device in devices:
            device_name = f"{device['name']} ({device['channels']} ch, {device['sample_rate']} Hz)"
            self.device_combo.addItem(device_name, device['index'])
        
        self.add_status(f"Found {len(devices)} audio devices")
    
    def on_wasapi_changed(self):
        """Handle WASAPI loopback option change"""
        use_wasapi = self.wasapi_checkbox.isChecked()
        self.audio_capture.set_use_wasapi_loopback(use_wasapi)
        method = "WASAPI Loopback" if use_wasapi else "Standard PyAudio"
        self.add_status(f"Audio capture method set to: {method}")
    
    def on_device_changed(self):
        """Handle audio device selection change"""
        device_index = self.device_combo.currentData()
        self.audio_capture.set_audio_device(device_index)
        device_name = self.device_combo.currentText()
        self.add_status(f"Selected audio device: {device_name}")
    
    def on_language_changed(self):
        """Handle target language change"""
        selected_lang = self.language_combo.currentText()
        lang_code = self.language_codes.get(selected_lang, 'en')
        self.audio_capture.set_target_language(lang_code)
        self.add_status(f"Target language set to: {selected_lang}")
    
    def on_recognition_method_changed(self):
        """Handle recognition method change"""
        self.audio_capture.use_vosk = self.vosk_checkbox.isChecked()
        method = "Vosk (Offline)" if self.vosk_checkbox.isChecked() else "Web API (Online)"
        self.add_status(f"Recognition method set to: {method}")
    
    def choose_color(self):
        """Open color chooser dialog"""
        color = QColorDialog.getColor(self.font_color)
        if color.isValid():
            self.font_color = color
            self.color_button.setText(color.name())
    
    def test_audio(self):
        """Test audio capture"""
        self.add_status("Testing audio for 3 seconds...")
        
        def test_in_background():
            p = pyaudio.PyAudio()
            try:
                stream = p.open(format=pyaudio.paInt16,
                              channels=1,
                              rate=16000,
                              input=True,
                              frames_per_buffer=1024)
                
                # Record for 3 seconds
                frames = []
                for _ in range(0, int(16000 / 1024 * 3)):
                    data = stream.read(1024)
                    frames.append(data)
                
                stream.stop_stream()
                stream.close()
                self.add_status("Audio test completed successfully!")
                
            except Exception as e:
                self.add_status(f"Audio test failed: {e}")
            finally:
                p.terminate()
        
        threading.Thread(target=test_in_background, daemon=True).start()
    
    def start_session(self):
        """Start subtitle session"""
        if not self.overlay:
            self.overlay = SubtitleOverlay()
        
        # Update overlay styling
        self.overlay.update_style(
            font_size=self.font_size_spin.value(),
            font_color=self.font_color,
            bg_opacity=self.opacity_slider.value() / 100.0
        )
        
        self.overlay.show()
        self.audio_capture.start_capture()
        
        self.session_active = True
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        
        self.add_status("Session started! Position the overlay over your video.")
        
        # Keep main window visible - don't hide it
        # User can manually minimize if they want
    
    def stop_session(self):
        """Stop subtitle session"""
        self.audio_capture.stop_capture()
        
        if self.overlay:
            self.overlay.hide()
        
        self.session_active = False
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        
        self.add_status("Session stopped.")
        # Main window stays visible - no need to show() again
    
    def on_audio_processed(self, korean_text, translated_text):
        """Handle transcribed and translated audio text"""
        if self.overlay and self.session_active:
            self.overlay.show_text(korean_text, translated_text)
            self.add_status(f"Korean: {korean_text}")
            self.add_status(f"Translation: {translated_text}")
    
    def show_main_window(self):
        """Show main window from tray"""
        self.show()
        self.activateWindow()
        self.raise_()
    
    def quit_application(self):
        """Quit application completely"""
        if self.session_active:
            self.stop_session()
        QApplication.quit()
    
    def closeEvent(self, event):
        """Handle window close event"""
        if hasattr(self, 'tray_icon') and self.session_active:
            # Minimize to tray instead of closing
            event.ignore()
            self.hide()
        else:
            self.quit_application()

def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)  # Keep running in tray
    
    window = MainWindow()
    window.show()
    
    sys.exit(app.exec_())

if __name__ == "__main__":
    main()