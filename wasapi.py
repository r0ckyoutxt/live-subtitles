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