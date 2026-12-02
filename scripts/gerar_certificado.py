import argparse
import ipaddress
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def gerar_certificado(pasta, enderecos):
    pasta = Path(pasta)
    pasta.mkdir(parents=True, exist_ok=True)
    certificado_destino = pasta / 'servidor.pem'
    chave_destino = pasta / 'servidor.key'
    if certificado_destino.exists() or chave_destino.exists():
        raise ValueError('Já existe um certificado ou chave nesta pasta. Escolha outra pasta.')
    nomes = [x509.DNSName('localhost'), x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]
    for endereco in enderecos:
        try:
            nomes.append(x509.IPAddress(ipaddress.ip_address(endereco)))
        except ValueError:
            nomes.append(x509.DNSName(endereco))
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    titular = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Remote File Explorer - demonstracao')])
    agora = datetime.now(timezone.utc)
    certificado = (x509.CertificateBuilder().subject_name(titular).issuer_name(titular)
                   .public_key(chave.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(agora - timedelta(minutes=5)).not_valid_after(agora + timedelta(days=30))
                   .add_extension(x509.SubjectAlternativeName(nomes), critical=False)
                   .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                   .add_extension(x509.SubjectKeyIdentifier.from_public_key(chave.public_key()), critical=False)
                   .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(chave.public_key()), critical=False)
                   .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                       key_encipherment=True, data_encipherment=False, key_agreement=False,
                       key_cert_sign=True, crl_sign=True, encipher_only=None, decipher_only=None), critical=True)
                   .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                   .sign(chave, hashes.SHA256()))
    with chave_destino.open('xb') as arquivo:
        arquivo.write(chave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
    chave_destino.chmod(0o600)
    with certificado_destino.open('xb') as arquivo:
        arquivo.write(certificado.public_bytes(serialization.Encoding.PEM))
    return certificado_destino, chave_destino


if __name__ == '__main__':
    argumentos = argparse.ArgumentParser(description='Gera um certificado local para demonstração HTTPS.')
    argumentos.add_argument('--pasta', default='certificados')
    argumentos.add_argument('--endereco', action='append', default=[], help='IP ou DNS do servidor; pode ser repetido.')
    opcoes = argumentos.parse_args()
    try:
        certificado, chave = gerar_certificado(opcoes.pasta, opcoes.endereco)
        print(f'Certificado público: {certificado}\nChave privada: {chave}')
    except ValueError as erro:
        raise SystemExit(str(erro))
