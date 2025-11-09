import hashlib
import base58
import random
import multiprocessing as mp
from multiprocessing import Value, Lock
import requests
import time
from ecdsa import SigningKey, SECP256k1
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ===== TELEGRAM CONFIGURATION =====
TELEGRAM_BOT_TOKEN = "8212941312:AAEXDwdHBiWHNNB2kESK6SUWVv0B82Y-e-o"  # Replace with your bot token
TELEGRAM_CHAT_ID = "6553604328"      # Replace with your chat ID
# ==================================

# Shared counters for multiprocessing
key_count = None
address_count = None
balance_found = None
lock = None

# Optimized API configuration - faster APIs prioritized
APIS = [
    {
        "name": "blockstream.info", 
        "url": "https://blockstream.info/api/address/{}/utxo",
        "type": "json_sum",
        "weight": 3,
        "timeout": 2
    },
    {
        "name": "blockchain.info",
        "url": "https://blockchain.info/q/addressbalance/{}",
        "type": "satoshi",
        "weight": 2,
        "timeout": 2
    },
    {
        "name": "blockcypher.com",
        "url": "https://api.blockcypher.com/v1/btc/main/addrs/{}/balance",
        "type": "json_balance",
        "weight": 1,
        "timeout": 2
    }
]

def send_telegram_message(message):
    """Send message to Telegram"""
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        data = {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": message,
            "parse_mode": "HTML"
        }
        response = requests.post(url, data=data, timeout=10)
        return response.status_code == 200
    except Exception as e:
        print(f"\n❌ Telegram error: {e}")
        return False

def create_session():
    """Create optimized session with aggressive connection pooling"""
    session = requests.Session()
    retry_strategy = Retry(
        total=1,
        backoff_factor=0.3,
        status_forcelist=[429, 500, 502, 503, 504],
    )
    adapter = HTTPAdapter(
        max_retries=retry_strategy,
        pool_connections=50,
        pool_maxsize=50,
        pool_block=False
    )
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session

def sha256(x):
    return hashlib.sha256(x).digest()

def ripemd160(x):
    return hashlib.new('ripemd160', x).digest()

def priv_to_wif(private_key, compressed=True):
    extended_key = b'\x80' + private_key
    if compressed:
        extended_key += b'\x01'
    checksum = sha256(sha256(extended_key))[:4]
    return base58.b58encode(extended_key + checksum).decode()

def pubkey_to_address(pubkey_bytes):
    """Optimized address generation"""
    pubkey_hash = ripemd160(sha256(pubkey_bytes))
    return base58.b58encode_check(b'\x00' + pubkey_hash).decode()

def get_balance_fast(address, session, api_index):
    """Optimized balance check with faster timeout and error handling"""
    api = APIS[api_index % len(APIS)]
    
    try:
        url = api["url"].format(address)
        response = session.get(url, timeout=api["timeout"])
        
        if response.status_code == 200:
            if api["type"] == "satoshi":
                balance = int(response.text)
                return balance / 100000000 if balance > 0 else 0
                
            elif api["type"] == "json_sum":
                data = response.json()
                if isinstance(data, list) and data:
                    return sum(utxo.get('value', 0) for utxo in data) / 100000000
                return 0
                
            elif api["type"] == "json_balance":
                data = response.json()
                balance = data.get('balance', 0)
                return balance / 100000000 if balance > 0 else 0
                
    except:
        pass
    
    return 0

def generate_keys_batch(process_start, process_end, batch_size=10):
    """Generate keys in batches for better CPU utilization"""
    batch = []
    for _ in range(batch_size):
        rand_int = random.randint(process_start, process_end)
        if rand_int == 0 or rand_int >= SECP256k1.order:
            continue
            
        privkey_bytes = rand_int.to_bytes(32, byteorder='big')
        
        sk = SigningKey.from_string(privkey_bytes, curve=SECP256k1)
        vk = sk.get_verifying_key()
        vk_string = vk.to_string()
        
        pubkey_compressed = (
            b'\x02' + vk_string[:32]
            if vk_string[-1] % 2 == 0
            else b'\x03' + vk_string[:32]
        )
        addr_compressed = pubkey_to_address(pubkey_compressed)
        
        batch.append({
            'privkey': privkey_bytes,
            'addr_compressed': addr_compressed,
            'vk_string': vk_string
        })
    
    return batch

def generate_and_check(process_id, start_hex, end_hex, start_time, check_uncompressed=False):
    """Optimized worker with batch processing and Telegram notifications"""
    global key_count, address_count, balance_found, lock
    
    local_counter = 0
    api_index = process_id
    session = create_session()
    
    range_size = (end_hex - start_hex) // mp.cpu_count()
    process_start = start_hex + (process_id * range_size)
    process_end = process_start + range_size if process_id < mp.cpu_count() - 1 else end_hex

    last_print = time.time()
    print_interval = 5

    while True:
        try:
            batch = generate_keys_batch(process_start, process_end, batch_size=5)
            
            for key_data in batch:
                balance_compressed = get_balance_fast(
                    key_data['addr_compressed'], 
                    session, 
                    api_index
                )
                api_index += 1
                
                balance_uncompressed = 0
                addr_uncompressed = ""
                
                if check_uncompressed and balance_compressed == 0:
                    pubkey_uncompressed = b'\x04' + key_data['vk_string']
                    addr_uncompressed = pubkey_to_address(pubkey_uncompressed)
                    balance_uncompressed = get_balance_fast(
                        addr_uncompressed, 
                        session, 
                        api_index
                    )
                    api_index += 1

                with lock:
                    key_count.value += 1
                    address_count.value += 2 if check_uncompressed and balance_compressed == 0 else 1
                    local_counter += 1

                    # Send Telegram notification if balance found
                    if balance_compressed > 0 or balance_uncompressed > 0:
                        balance_found.value += 1
                        total_balance = balance_compressed + balance_uncompressed
                        
                        # Create Telegram message
                        message = f"🎉 <b>BALANCE FOUND!</b> 🎉\n\n"
                        message += f"⏰ <b>Time:</b> {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                        message += f"🔑 <b>Private Key:</b>\n<code>{key_data['privkey'].hex()}</code>\n\n"
                        message += f"🔐 <b>WIF Compressed:</b>\n<code>{priv_to_wif(key_data['privkey'], True)}</code>\n\n"
                        
                        if check_uncompressed:
                            message += f"🔓 <b>WIF Uncompressed:</b>\n<code>{priv_to_wif(key_data['privkey'], False)}</code>\n\n"
                        
                        message += f"📍 <b>Compressed Address:</b>\n<code>{key_data['addr_compressed']}</code>\n"
                        message += f"💰 <b>Balance:</b> {balance_compressed:.8f} BTC\n\n"
                        
                        if addr_uncompressed:
                            message += f"📍 <b>Uncompressed Address:</b>\n<code>{addr_uncompressed}</code>\n"
                            message += f"💰 <b>Balance:</b> {balance_uncompressed:.8f} BTC\n\n"
                        
                        message += f"💎 <b>Total Balance:</b> {total_balance:.8f} BTC"
                        
                        # Send to Telegram
                        send_telegram_message(message)
                        
                        # Print to console
                        print(f"\n{'='*60}")
                        print(f"🎉🎉🎉 BALANCE FOUND! 🎉🎉🎉")
                        print(f"{'='*60}")
                        print(f"Address: {key_data['addr_compressed'] if balance_compressed > 0 else addr_uncompressed}")
                        print(f"Balance: {total_balance:.8f} BTC")
                        print(f"Private Key: {key_data['privkey'].hex()}")
                        print(f"Telegram notification sent!")
                        print(f"{'='*60}\n")

                current_time = time.time()
                if current_time - last_print >= print_interval:
                    elapsed = max(current_time - start_time, 1)
                    keys_per_sec = key_count.value / elapsed
                    print(f"\r[P{process_id}] Keys: {key_count.value:,} | "
                          f"Addrs: {address_count.value:,} | Found: {balance_found.value} | "
                          f"Speed: {keys_per_sec:.1f} k/s", end='', flush=True)
                    last_print = current_time

        except KeyboardInterrupt:
            break
        except Exception:
            continue

def test_api_speed():
    """Test all APIs and show speeds"""
    print("\n🔍 Testing API speeds...")
    test_addr = "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"
    session = create_session()
    
    for api in APIS:
        start = time.time()
        try:
            url = api["url"].format(test_addr)
            response = session.get(url, timeout=5)
            elapsed = (time.time() - start) * 1000
            
            if response.status_code == 200:
                print(f"  ✓ {api['name']}: {elapsed:.0f}ms")
            else:
                print(f"  ✗ {api['name']}: Failed")
        except Exception:
            print(f"  ✗ {api['name']}: Error")
    print()

def test_telegram():
    """Test Telegram connection"""
    print("\n📱 Testing Telegram connection...")
    test_message = "✅ Bitcoin Balance Checker connected successfully!"
    if send_telegram_message(test_message):
        print("  ✓ Telegram test message sent successfully!")
    else:
        print("  ✗ Telegram test failed. Check your bot token and chat ID.")
    print()

def init_worker(shared_key_count, shared_address_count, shared_balance_found, shared_lock):
    """Initialize shared variables for each worker process"""
    global key_count, address_count, balance_found, lock
    key_count = shared_key_count
    address_count = shared_address_count
    balance_found = shared_balance_found
    lock = shared_lock

def main():
    global key_count, address_count, balance_found, lock
    
    print("="*60)
    print("  Bitcoin Balance Checker - Telegram Edition")
    print("="*60)
    
    # Test APIs and Telegram
    test_api_speed()
    test_telegram()
    
    print("Enter Start Range (hex) [default: 1]:")
    start_input = input().strip() or "1"
    print("Enter End Range (hex) [default: FFFFFFFFFFFFFFFF]:")
    end_input = input().strip() or "FFFFFFFFFFFFFFFF"
    
    print("\nCheck uncompressed addresses? (y/n) [default: n]:")
    check_uncompressed = input().strip().lower() == 'y'

    try:
        start = int(start_input, 16)
        end = int(end_input, 16)
    except ValueError:
        print("❌ Invalid hexadecimal input.")
        return

    if start >= end or end > SECP256k1.order:
        print("❌ Invalid range.")
        return

    key_count = Value('i', 0)
    address_count = Value('i', 0)
    balance_found = Value('i', 0)
    lock = Lock()

    num_processes = mp.cpu_count()
    
    print(f"\n{'='*60}")
    print(f"🚀 Range: {hex(start)} to {hex(end)}")
    print(f"💡 APIs: {len(APIS)} with load balancing")
    print(f"⚡ CPU Cores: {num_processes}")
    print(f"📊 Check uncompressed: {'Yes' if check_uncompressed else 'No'}")
    print(f"📱 Telegram notifications: Enabled")
    print(f"⚡ Est. speed: {num_processes * 5}-{num_processes * 15} keys/sec")
    print(f"{'='*60}\n")

    start_time = time.time()

    with mp.Pool(
        processes=num_processes,
        initializer=init_worker,
        initargs=(key_count, address_count, balance_found, lock)
    ) as pool:
        try:
            results = [
                pool.apply_async(generate_and_check, (i, start, end, start_time, check_uncompressed))
                for i in range(num_processes)
            ]
            
            for result in results:
                result.wait()
                
        except KeyboardInterrupt:
            print("\n\n⏸️  Stopping scan...")
            pool.terminate()
            pool.join()
            elapsed = time.time() - start_time
            print(f"\nTotal runtime: {elapsed:.1f} seconds")
            print(f"Keys checked: {key_count.value:,}")
            print(f"Addresses checked: {address_count.value:,}")
            print(f"Average speed: {key_count.value/elapsed:.1f} keys/sec")
            print(f"Balances found: {balance_found.value}")

if __name__ == '__main__':
    mp.freeze_support()
    main()