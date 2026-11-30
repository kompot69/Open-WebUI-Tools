"""
title: SSH Executor
description: Execute commands on remote SSH servers. Supports password and private key authentication. Configure servers with name, ip, port, username, and either password or key_file.
author: Kompot69, Qwen 3.8
funding_url: https://github.com/kompot69/Open-WebUI-Tools
version: 2.0.0
requirements: paramiko
"""
from pydantic import BaseModel, Field
from typing import Optional
import json
import os

try:
    import paramiko
except ImportError:
    paramiko = None


class ServerConfig(BaseModel):
    name: str = Field(description="Server name (unique identifier)")
    ip: str = Field(description="Server IP address or hostname")
    port: int = Field(default=22, description="SSH port")
    username: str = Field(description="SSH username")
    password: Optional[str] = Field(default=None, description="SSH password (use with password auth)")
    key_file: Optional[str] = Field(default=None, description="Path to SSH private key file (use with key auth)")
    key_passphrase: Optional[str] = Field(default=None, description="Passphrase for the private key (optional)")


class Tools:
    class Valves(BaseModel):
        SERVERS: str = Field(
            default='[{"name":"web-server","ip":"192.168.1.10","port":22,"username":"root","password":"secret"}]',
            description="JSON array of server configs: [{name, ip, port, username, password/key_file, ...}]"
        )
        COMMAND_TIMEOUT: int = Field(
            default=30,
            ge=5,
            le=300,
            description="Default command execution timeout in seconds"
        )
        CONNECT_TIMEOUT: int = Field(
            default=10,
            ge=3,
            le=60,
            description="SSH connection timeout in seconds"
        )

    def __init__(self):
        self.valves = self.Valves()

    def _get_servers(self) -> list:
        """Parse server configurations from valves."""
        try:
            servers = json.loads(self.valves.SERVERS)
            if not isinstance(servers, list):
                return []
            result = []
            for s in servers:
                if isinstance(s, dict) and s.get("name") and s.get("ip"):
                    result.append(ServerConfig(**s))
            return result
        except (json.JSONDecodeError, Exception) as e:
            return []

    def _find_server(self, name: str) -> Optional[ServerConfig]:
        """Find a server by name."""
        for s in self._get_servers():
            if s.name == name:
                return s
        return None

    async def list_servers(self) -> str:
        """
        List all configured SSH servers with their connection details.
        Use when the user wants to see which servers are available for SSH commands.
        """
        servers = self._get_servers()
        if not servers:
            return "No SSH servers configured."

        lines = []
        for s in servers:
            auth = "key" if s.key_file else "password"
            lines.append(f"• {s.name}: {s.ip}:{s.port} (user: {s.username}, auth: {auth})")

        return f"Configured SSH servers ({len(servers)}):\n" + "\n".join(lines)

    async def execute_ssh_command(self, name: str, command: str, timeout: Optional[int] = None) -> str:
        """
        Execute a command on a configured SSH server and return the output.
        Use when the user wants to run a command on one of the pre-configured servers.
        For ad-hoc servers, use ssh_execute_with_connection instead.
        :param name: Name of the configured server
        :param command: Shell command to execute
        :param timeout: Optional override for command timeout (seconds)
        """
        server = self._find_server(name)
        if not server:
            available = [s.name for s in self._get_servers()]
            return f"Server '{name}' not found. Available servers: {', '.join(available)}"

        return await self._run_ssh(
            ip=server.ip,
            port=server.port,
            username=server.username,
            password=server.password,
            key_file=server.key_file,
            key_passphrase=server.key_passphrase,
            command=command,
            timeout=timeout
        )

    async def ssh_execute_with_connection(self, ip: str, port: int, username: str, command: str,
                                          password: Optional[str] = None,
                                          key_file: Optional[str] = None,
                                          key_passphrase: Optional[str] = None,
                                          timeout: Optional[int] = None) -> str:
        """
        Execute a command on an SSH server using direct connection parameters.
        Use when the server is not pre-configured or when connecting to a new server.
        Supports both password and private key authentication.
        :param ip: Server IP address or hostname
        :param port: SSH port (default: 22)
        :param username: SSH username
        :param password: SSH password (for password auth)
        :param key_file: Path to private key file (for key auth)
        :param key_passphrase: Passphrase for the private key (optional)
        :param command: Shell command to execute
        :param timeout: Optional command timeout in seconds
        """
        return await self._run_ssh(
            ip=ip,
            port=port,
            username=username,
            password=password,
            key_file=key_file,
            key_passphrase=key_passphrase,
            command=command,
            timeout=timeout
        )

    async def _run_ssh(self, ip: str, port: int, username: str, command: str,
                       password: Optional[str] = None,
                       key_file: Optional[str] = None,
                       key_passphrase: Optional[str] = None,
                       timeout: Optional[int] = None) -> str:
        """Internal method to execute SSH command."""
        if paramiko is None:
            return "Error: paramiko library not installed. Run: pip install paramiko"

        effective_timeout = timeout if timeout else self.valves.COMMAND_TIMEOUT

        try:
            ssh = paramiko.SSHClient()
            ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

            # Try key-based auth first if key_file is provided
            if key_file:
                if not os.path.exists(key_file):
                    return f"SSH key file not found: {key_file}"
                try:
                    if key_passphrase:
                        pkey = paramiko.RSAKey.from_private_key_file(key_file, password=key_passphrase)
                    else:
                        pkey = paramiko.RSAKey.from_private_key_file(key_file)
                    ssh.connect(
                        hostname=ip,
                        port=port,
                        username=username,
                        pkey=pkey,
                        timeout=self.valves.CONNECT_TIMEOUT
                    )
                except paramiko.SSHException:
                    # Try other key types
                    try:
                        if key_passphrase:
                            pkey = paramiko.Ed25519Key.from_private_key_file(key_file, password=key_passphrase)
                        else:
                            pkey = paramiko.Ed25519Key.from_private_key_file(key_file)
                        ssh.connect(
                            hostname=ip,
                            port=port,
                            username=username,
                            pkey=pkey,
                            timeout=self.valves.CONNECT_TIMEOUT
                        )
                    except paramiko.SSHException:
                        if key_passphrase:
                            pkey = paramiko.ECDSAKey.from_private_key_file(key_file, password=key_passphrase)
                        else:
                            pkey = paramiko.ECDSAKey.from_private_key_file(key_file)
                        ssh.connect(
                            hostname=ip,
                            port=port,
                            username=username,
                            pkey=pkey,
                            timeout=self.valves.CONNECT_TIMEOUT
                        )
            elif password:
                ssh.connect(
                    hostname=ip,
                    port=port,
                    username=username,
                    password=password,
                    timeout=self.valves.CONNECT_TIMEOUT
                )
            else:
                return f"SSH auth method not specified for {username}@{ip}:{port}"

            stdin, stdout, stderr = ssh.exec_command(command, timeout=effective_timeout)

            output = stdout.read().decode('utf-8', errors='replace').strip()
            error = stderr.read().decode('utf-8', errors='replace').strip()
            exit_code = stdout.channel.recv_exit_status()

            ssh.close()

            result = f"Exit code: {exit_code}\n"
            if output:
                result += f"Output:\n{output}"
            if error:
                if output:
                    result += f"\n\nStderr:\n{error}"
                else:
                    result += f"Error:\n{error}"

            return result

        except paramiko.AuthenticationException:
            return f"SSH authentication failed for {username}@{ip}:{port}"
        except paramiko.SSHException as e:
            return f"SSH error connecting to {ip}:{port}: {str(e)}"
        except Exception as e:
            return f"Error executing command on {ip}:{port}: {str(e)}"


# test: list_servers()
# test: none
# test: none
