//go:build darwin

package account

import (
	"crypto/aes"
	"crypto/cipher"
	"crypto/rand"
	"encoding/base64"
	"errors"
	"os/exec"
	"strings"
	"sync"
)

// DefaultProtector on macOS keeps a random AES-256 key in the login Keychain
// and encrypts account data with AES-GCM.  The Python shell normally passes
// the same key through PAN_ENGINE_KEY; this default also protects direct
// engine/CLI use instead of silently storing credentials in plain text.
func DefaultProtector() Protector { return &keychainProtector{} }

type keychainProtector struct {
	once sync.Once
	aead cipher.AEAD
	err  error
}

func (p *keychainProtector) cipher() (cipher.AEAD, error) {
	p.once.Do(func() {
		key, err := keychainKey()
		if err != nil {
			p.err = err
			return
		}
		block, err := aes.NewCipher(key)
		if err != nil {
			p.err = err
			return
		}
		p.aead, p.err = cipher.NewGCM(block)
	})
	return p.aead, p.err
}

func keychainKey() ([]byte, error) {
	const service = "VideoDownloader.SecureStore"
	const accountName = "pan-engine-key"
	out, err := exec.Command("/usr/bin/security", "find-generic-password",
		"-a", accountName, "-s", service, "-w").Output()
	if err == nil {
		key, derr := base64.StdEncoding.DecodeString(strings.TrimSpace(string(out)))
		if derr == nil && len(key) == 32 {
			return key, nil
		}
	}
	key := make([]byte, 32)
	if _, err := rand.Read(key); err != nil {
		return nil, err
	}
	encoded := base64.StdEncoding.EncodeToString(key)
	if err := exec.Command("/usr/bin/security", "add-generic-password", "-U",
		"-a", accountName, "-s", service, "-w", encoded).Run(); err != nil {
		return nil, errors.New("无法把网盘账号加密密钥保存到 macOS 钥匙串")
	}
	return key, nil
}

func (p *keychainProtector) Protect(plain []byte) ([]byte, error) {
	aead, err := p.cipher()
	if err != nil {
		return nil, err
	}
	nonce := make([]byte, aead.NonceSize())
	if _, err := rand.Read(nonce); err != nil {
		return nil, err
	}
	return aead.Seal(nonce, nonce, plain, nil), nil
}

func (p *keychainProtector) Unprotect(data []byte) ([]byte, error) {
	aead, err := p.cipher()
	if err != nil {
		return nil, err
	}
	if len(data) < aead.NonceSize() {
		return nil, errors.New("加密数据不完整")
	}
	return aead.Open(nil, data[:aead.NonceSize()], data[aead.NonceSize():], nil)
}
